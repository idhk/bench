"""Atomic single-file publication and per-Bench file locking."""

import errno
import math
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

if os.name == "posix":
	import fcntl
elif os.name == "nt":
	import msvcrt


class UnsafeFileTargetError(ValueError):
	"""Raised when a publication or lock target loses stable identity."""


class BenchFileLockTimeout(TimeoutError):
	"""Raised when a per-Bench file lock cannot be acquired in time."""

	def __init__(self, bench_path: Path, lock_path: Path, timeout: float):
		self.bench_path = bench_path
		self.lock_path = lock_path
		self.timeout = timeout
		super().__init__(
			f"timed out after {timeout:g}s waiting for Bench lock {lock_path}"
		)


def open_lock_file(path: Path, flags: int) -> int:
	"""Use one parent spelling for flock on case-insensitive WSL mounts."""
	if sys.platform != "linux" or "microsoft" not in os.uname().release.lower():
		return os.open(path, flags, 0o600)

	# DrvFS can give different flock domains to paths for the same inode.
	# Fold only aliases of the original directory. Never create a lock in
	# an unrelated lower-case directory on a case-sensitive filesystem.
	parent = path.parent
	folded = Path(str(parent).casefold())
	if folded == parent:
		return os.open(path, flags, 0o600)
	try:
		directory = os.open(folded, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH)
	except (FileNotFoundError, NotADirectoryError, PermissionError):
		return os.open(path, flags, 0o600)
	try:
		if not os.path.samestat(parent.lstat(), os.fstat(directory)):
			return os.open(path, flags, 0o600)
		return os.open(path.name, flags, 0o600, dir_fd=directory)
	finally:
		os.close(directory)


def _regular_file_snapshot(path: Path) -> tuple[int, int, int] | None:
	try:
		metadata = path.lstat()
	except FileNotFoundError:
		return None

	if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
		raise UnsafeFileTargetError(f"target must be a regular file: {path}")
	return metadata.st_dev, metadata.st_ino, metadata.st_mode


def fsync_directory(directory: str | os.PathLike[str]) -> None:
	"""Flush directory metadata when the platform supports directory fsync.

	Native Windows cannot portably open directories for ``os.fsync``.  Atomic
	writes still flush file data before replacement there, but publication has no
	separate directory-metadata durability barrier.
	"""
	if sys.platform == "win32":
		return

	directory = Path(directory)
	flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
	unsupported_errors = {
		errno.EINVAL,
		getattr(errno, "ENOTSUP", errno.EINVAL),
	}
	try:
		directory_fd = os.open(directory, flags)
	except OSError as error:
		if error.errno in unsupported_errors:
			return
		raise

	try:
		try:
			os.fsync(directory_fd)
		except OSError as error:
			if error.errno not in unsupported_errors:
				raise
	finally:
		os.close(directory_fd)


def atomic_write_text(
	path: str | os.PathLike[str],
	content: str,
	*,
	mode: int | None = None,
) -> None:
	"""Atomically replace a regular text file from a same-directory temporary.

	Existing targets retain their mode.  A missing target requires an explicit
	mode so callers cannot accidentally publish a ``mkstemp``-private file where
	the historic contract expected a shared manifest.  File data is flushed before
	replacement, and the containing directory is fsynced where supported.
	"""
	if not isinstance(content, str):
		raise TypeError("content must be pre-serialized text")
	if mode is not None and (isinstance(mode, bool) or not isinstance(mode, int)):
		raise TypeError("mode must be an integer or None")
	if mode is not None and not 0 <= mode <= 0o7777:
		raise ValueError("mode must be between 0 and 0o7777")

	raw_target = Path(path)
	if raw_target.name in {"", ".", ".."}:
		raise ValueError("path must name a file")
	parent = raw_target.parent.resolve(strict=True)
	if not parent.is_dir():
		raise NotADirectoryError(parent)
	target = parent / raw_target.name
	original_snapshot = _regular_file_snapshot(target)
	if original_snapshot is None:
		if mode is None:
			raise ValueError("mode is required when creating a new file")
		target_mode = mode
	else:
		target_mode = stat.S_IMODE(original_snapshot[2])

	temporary_path: Path | None = None
	file_descriptor: int | None = None
	try:
		file_descriptor, temporary_name = tempfile.mkstemp(
			prefix=f".{target.name}.", suffix=".tmp", dir=parent
		)
		temporary_path = Path(temporary_name)
		if hasattr(os, "fchmod"):
			os.fchmod(file_descriptor, target_mode)
		else:
			os.chmod(temporary_path, target_mode)
		with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="") as handle:
			file_descriptor = None
			handle.write(content)
			handle.flush()
			os.fsync(handle.fileno())

		if _regular_file_snapshot(target) != original_snapshot:
			raise UnsafeFileTargetError(f"target changed before replacement: {target}")
		os.replace(temporary_path, target)
		temporary_path = None
		fsync_directory(parent)
	finally:
		if file_descriptor is not None:
			os.close(file_descriptor)
		if temporary_path is not None:
			temporary_path.unlink(missing_ok=True)


class BenchFileLock:
	"""A bounded advisory lock on a persistent inode within a Bench."""

	_POLL_INTERVAL = 0.05

	def __init__(
		self,
		bench_path: str | os.PathLike[str],
		name: str,
		*,
		timeout: float = 10.0,
		location: str = "sites",
	):
		if os.name not in {"posix", "nt"}:
			raise NotImplementedError(f"file locking is unsupported on {os.name}")
		if not isinstance(name, str):
			raise TypeError("lock name must be a string")
		if (
			not name
			or name in {".", ".."}
			or "\0" in name
			or Path(name).name != name
			or "/" in name
			or "\\" in name
		):
			raise ValueError("lock name must be one path component")
		if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
			raise TypeError("timeout must be a number")
		timeout = float(timeout)
		if not math.isfinite(timeout):
			raise ValueError("timeout must be finite")
		if timeout < 0:
			raise ValueError("timeout must not be negative")
		if not isinstance(location, str):
			raise TypeError("location must be a string")
		if location not in {"sites", "root"}:
			raise ValueError("location must be 'sites' or 'root'")

		self.bench_path = Path(bench_path).resolve(strict=True)
		if not self.bench_path.is_dir():
			raise NotADirectoryError(self.bench_path)
		sites_path = self.bench_path / "sites"
		if location == "sites":
			sites_metadata = sites_path.lstat()
			if stat.S_ISLNK(sites_metadata.st_mode) or not stat.S_ISDIR(
				sites_metadata.st_mode
			):
				raise UnsafeFileTargetError(
					f"Bench sites path must be a real directory: {sites_path}"
				)
			self.sites_path = sites_path.resolve(strict=True)
			if self.sites_path.parent != self.bench_path:
				raise UnsafeFileTargetError(
					f"Bench sites path escaped the Bench root: {sites_path}"
				)
			self.lock_directory = self.sites_path
		else:
			self.sites_path = sites_path
			self.lock_directory = self.bench_path

		self.location = location
		self._lock_directory_identity = self._directory_identity(
			self.lock_directory
		)
		self.lock_path = self.lock_directory / name
		self.timeout = timeout
		self._file_descriptor: int | None = None

	@property
	def locked(self) -> bool:
		return self._file_descriptor is not None

	@staticmethod
	def _directory_identity(directory: Path) -> tuple[int, int]:
		try:
			metadata = directory.lstat()
		except (FileNotFoundError, NotADirectoryError) as error:
			raise UnsafeFileTargetError(
				f"lock directory must remain a stable real directory: {directory}"
			) from error
		if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
			raise UnsafeFileTargetError(
				f"lock directory must remain a stable real directory: {directory}"
			)
		return metadata.st_dev, metadata.st_ino

	def _validate_lock_directory(self) -> None:
		if (
			self._directory_identity(self.lock_directory)
			!= self._lock_directory_identity
		):
			raise UnsafeFileTargetError(
				f"lock directory identity changed: {self.lock_directory}"
			)

	def _validate_lock_file(self, file_descriptor: int) -> None:
		self._validate_lock_directory()
		try:
			descriptor_metadata = os.fstat(file_descriptor)
			path_metadata = self.lock_path.lstat()
		except OSError as error:
			raise UnsafeFileTargetError(
				f"lock path must remain a stable regular file: {self.lock_path}"
			) from error
		if (
			stat.S_ISLNK(path_metadata.st_mode)
			or not stat.S_ISREG(path_metadata.st_mode)
			or not stat.S_ISREG(descriptor_metadata.st_mode)
			or (descriptor_metadata.st_dev, descriptor_metadata.st_ino)
			!= (path_metadata.st_dev, path_metadata.st_ino)
		):
			raise UnsafeFileTargetError(
				f"lock path must remain a stable regular file: {self.lock_path}"
			)
		self._validate_lock_directory()

	def revalidate(self) -> None:
		"""Fail closed unless the acquired directory, path, and inode still match."""
		if self._file_descriptor is None:
			raise RuntimeError("BenchFileLock is not acquired")
		self._validate_lock_file(self._file_descriptor)

	def _open_lock_file(self) -> int:
		self._validate_lock_directory()
		try:
			path_metadata = self.lock_path.lstat()
		except FileNotFoundError:
			path_metadata = None
		if path_metadata is not None and (
			stat.S_ISLNK(path_metadata.st_mode)
			or not stat.S_ISREG(path_metadata.st_mode)
		):
			raise UnsafeFileTargetError(
				f"lock path must be a stable regular file: {self.lock_path}"
			)

		flags = os.O_RDWR | os.O_CREAT
		flags |= getattr(os, "O_CLOEXEC", 0)
		flags |= getattr(os, "O_NOFOLLOW", 0)
		try:
			file_descriptor = open_lock_file(self.lock_path, flags)
		except OSError as error:
			if error.errno == errno.ELOOP:
				raise UnsafeFileTargetError(
					f"lock path must be a stable regular file: {self.lock_path}"
				) from error
			raise
		try:
			self._validate_lock_file(file_descriptor)
		except BaseException:
			os.close(file_descriptor)
			raise
		return file_descriptor

	@staticmethod
	def _try_acquire(file_descriptor: int) -> bool:
		try:
			if os.name == "posix":
				fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
			else:
				if os.fstat(file_descriptor).st_size == 0:
					os.write(file_descriptor, b"\0")
				os.lseek(file_descriptor, 0, os.SEEK_SET)
				msvcrt.locking(file_descriptor, msvcrt.LK_NBLCK, 1)
		except OSError as error:
			if error.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
				return False
			raise
		return True

	def acquire(self) -> "BenchFileLock":
		if self.locked:
			raise RuntimeError("BenchFileLock is not reentrant")

		file_descriptor = self._open_lock_file()
		deadline = time.monotonic() + self.timeout
		try:
			while not self._try_acquire(file_descriptor):
				self._validate_lock_file(file_descriptor)
				remaining = deadline - time.monotonic()
				if remaining <= 0:
					raise BenchFileLockTimeout(
						self.bench_path, self.lock_path, self.timeout
					)
				time.sleep(min(self._POLL_INTERVAL, remaining))
			self._validate_lock_file(file_descriptor)
		except BaseException:
			os.close(file_descriptor)
			raise

		self._file_descriptor = file_descriptor
		return self

	def release(self) -> None:
		if self._file_descriptor is None:
			raise RuntimeError("BenchFileLock is not acquired")

		file_descriptor = self._file_descriptor
		self._file_descriptor = None
		try:
			if os.name == "posix":
				fcntl.flock(file_descriptor, fcntl.LOCK_UN)
			else:
				os.lseek(file_descriptor, 0, os.SEEK_SET)
				msvcrt.locking(file_descriptor, msvcrt.LK_UNLCK, 1)
		finally:
			os.close(file_descriptor)

	def __enter__(self) -> "BenchFileLock":
		return self.acquire()

	def __exit__(self, exc_type, exc_value, traceback) -> None:
		self.release()
