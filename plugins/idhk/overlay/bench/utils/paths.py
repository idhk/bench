"""Validated filesystem identities for destructive Bench boundaries.

These guards revalidate path components and inode identity immediately before a
mutation.  They narrow check/use windows but cannot eliminate a POSIX ancestor
swap between the final check and a path-based syscall.  Callers needing that
stronger guarantee must use descriptor-relative traversal and mutation.
"""

import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path


class UnsafePathError(ValueError):
	"""Base error for a path that cannot be used safely."""


class ProtectedPathError(UnsafePathError):
	"""Raised for a filesystem root or the user's home directory itself."""


class SymlinkPathError(UnsafePathError):
	"""Raised when a path violates the explicit symlink policy."""


class PathIdentityError(UnsafePathError):
	"""Raised when a validated filesystem identity has changed."""


@dataclass(frozen=True)
class FileIdentity:
	device: int
	inode: int
	mode: int

	@classmethod
	def from_stat(cls, metadata: os.stat_result) -> "FileIdentity":
		return cls(metadata.st_dev, metadata.st_ino, metadata.st_mode)

	@property
	def file_type(self) -> int:
		return stat.S_IFMT(self.mode)

	def matches(self, metadata: os.stat_result) -> bool:
		return (
			self.device == metadata.st_dev
			and self.inode == metadata.st_ino
			and self.file_type == stat.S_IFMT(metadata.st_mode)
		)


def _home_directory() -> Path:
	return Path.home().resolve(strict=False)


def _absolute_lexical_path(raw: str | os.PathLike[str]) -> Path:
	if isinstance(raw, bytes):
		raise TypeError("path must be text or a path-like object")
	value = os.fspath(raw)
	if not isinstance(value, str):
		raise TypeError("path must resolve to text")
	if "\0" in value:
		raise UnsafePathError("path must not contain NUL")
	path = Path(value)
	return path if path.is_absolute() else Path.cwd() / path


def _ensure_no_symlink_components(
	path: Path, *, allow_missing: bool = False
) -> None:
	parts = path.parts
	current = Path(parts[0])
	metadata = current.lstat()
	if stat.S_ISLNK(metadata.st_mode):
		raise SymlinkPathError(f"symlink path component is not allowed: {current}")
	for component in parts[1:]:
		if component == os.curdir:
			continue
		if component == os.pardir:
			current = current.parent
			continue
		current /= component
		try:
			metadata = current.lstat()
		except FileNotFoundError:
			if allow_missing:
				continue
			raise
		if stat.S_ISLNK(metadata.st_mode):
			raise SymlinkPathError(
				f"symlink path component is not allowed: {current}"
			)


def _directory_identity(path: Path) -> FileIdentity:
	metadata = path.lstat()
	if stat.S_ISLNK(metadata.st_mode):
		raise SymlinkPathError(f"directory must not be a symlink: {path}")
	if not stat.S_ISDIR(metadata.st_mode):
		raise UnsafePathError(f"path must be a directory: {path}")
	return FileIdentity.from_stat(metadata)


@dataclass(frozen=True, init=False)
class SafePath:
	anchor: Path
	path: Path
	anchor_identity: FileIdentity
	identity: FileIdentity | None
	_leaf_symlink: bool = field(repr=False)
	_allow_leaf_symlink: bool = field(repr=False)
	_guard: "SafePath | None" = field(default=None, repr=False, compare=False)

	def __init__(self, *_args, **_kwargs):
		raise TypeError("SafePath instances must come from a validation constructor")

	@classmethod
	def _validated(
		cls,
		*,
		anchor: Path,
		path: Path,
		anchor_identity: FileIdentity,
		identity: FileIdentity | None,
		leaf_symlink: bool,
		allow_leaf_symlink: bool,
		guard: "SafePath | None" = None,
	) -> "SafePath":
		instance = object.__new__(cls)
		object.__setattr__(instance, "anchor", anchor)
		object.__setattr__(instance, "path", path)
		object.__setattr__(instance, "anchor_identity", anchor_identity)
		object.__setattr__(instance, "identity", identity)
		object.__setattr__(instance, "_leaf_symlink", leaf_symlink)
		object.__setattr__(instance, "_allow_leaf_symlink", allow_leaf_symlink)
		object.__setattr__(instance, "_guard", guard)
		return instance

	@classmethod
	def root_argument(
		cls,
		raw: str | os.PathLike[str],
		*,
		must_exist: bool = True,
	) -> "SafePath":
		raw_path = _absolute_lexical_path(raw)
		_ensure_no_symlink_components(raw_path, allow_missing=True)
		lexical_path = Path(os.path.normpath(raw_path))
		if must_exist:
			_ensure_no_symlink_components(lexical_path)
		else:
			_ensure_no_symlink_components(lexical_path.parent)
			try:
				leaf_metadata = lexical_path.lstat()
			except FileNotFoundError:
				pass
			else:
				if stat.S_ISLNK(leaf_metadata.st_mode):
					raise SymlinkPathError(f"root must not be a symlink: {lexical_path}")
		parent = lexical_path.parent.resolve(strict=True)
		_ensure_no_symlink_components(parent)
		path = parent / lexical_path.name if lexical_path.name else parent

		filesystem_root = Path(path.anchor).resolve(strict=True)
		if path == filesystem_root or path == _home_directory():
			raise ProtectedPathError(f"protected path is not allowed: {path}")

		anchor_identity = _directory_identity(parent)
		try:
			metadata = path.lstat()
		except FileNotFoundError:
			if must_exist:
				raise
			identity = None
		else:
			if stat.S_ISLNK(metadata.st_mode):
				raise SymlinkPathError(f"root must not be a symlink: {path}")
			if not stat.S_ISDIR(metadata.st_mode):
				raise UnsafePathError(f"root must be a directory: {path}")
			identity = FileIdentity.from_stat(metadata)
			path = path.resolve(strict=True)

		return cls._validated(
			anchor=parent,
			path=path,
			anchor_identity=anchor_identity,
			identity=identity,
			leaf_symlink=False,
			allow_leaf_symlink=False,
		)

	@classmethod
	def child_component(
		cls,
		anchor: "SafePath | str | os.PathLike[str]",
		component: str,
		*,
		must_exist: bool = True,
		allow_leaf_symlink: bool = False,
	) -> "SafePath":
		if not isinstance(component, str):
			raise TypeError("component must be a string")
		if (
			not component
			or component in {".", ".."}
			or "\0" in component
			or "/" in component
			or "\\" in component
			or Path(component).is_absolute()
		):
			raise UnsafePathError("component must be one path component")
		if not isinstance(allow_leaf_symlink, bool):
			raise TypeError("allow_leaf_symlink must be a boolean")

		anchor_guard = (
			anchor if isinstance(anchor, SafePath) else cls.root_argument(anchor)
		)
		anchor_guard.revalidate()
		if anchor_guard.identity is None or not stat.S_ISDIR(
			anchor_guard.identity.mode
		):
			raise UnsafePathError(f"anchor must be an existing directory: {anchor_guard.path}")

		anchor_path = anchor_guard.path
		path = anchor_path / component
		if path.parent != anchor_path:
			raise UnsafePathError(f"child escaped its anchor: {path}")
		try:
			metadata = path.lstat()
		except FileNotFoundError:
			if must_exist:
				raise
			identity = None
			leaf_symlink = False
		else:
			leaf_symlink = stat.S_ISLNK(metadata.st_mode)
			if leaf_symlink and not allow_leaf_symlink:
				raise SymlinkPathError(f"symlink leaf is not allowed: {path}")
			identity = FileIdentity.from_stat(metadata)
			if not leaf_symlink:
				path = path.resolve(strict=True)
				if path.parent != anchor_path:
					raise UnsafePathError(f"child escaped its anchor: {path}")

		return cls._validated(
			anchor=anchor_path,
			path=path,
			anchor_identity=anchor_guard.identity,
			identity=identity,
			leaf_symlink=leaf_symlink,
			allow_leaf_symlink=allow_leaf_symlink,
			guard=anchor_guard,
		)

	@property
	def exists(self) -> bool:
		return self.identity is not None

	@property
	def leaf_is_symlink(self) -> bool:
		return self._leaf_symlink

	def __fspath__(self) -> str:
		return os.fspath(self.path)

	def revalidate(self) -> None:
		if self._guard is not None:
			self._guard.revalidate()
		_ensure_no_symlink_components(self.anchor)
		anchor_metadata = self.anchor.lstat()
		if not self.anchor_identity.matches(anchor_metadata):
			raise PathIdentityError(f"anchor identity changed: {self.anchor}")

		try:
			metadata = self.path.lstat()
		except FileNotFoundError:
			if self.identity is None:
				return
			raise PathIdentityError(f"validated path disappeared: {self.path}") from None

		if self.identity is None:
			raise PathIdentityError(f"missing path appeared after validation: {self.path}")
		if not self.identity.matches(metadata):
			raise PathIdentityError(f"path identity changed: {self.path}")
		if self._leaf_symlink:
			if not self._allow_leaf_symlink or not stat.S_ISLNK(metadata.st_mode):
				raise SymlinkPathError(f"symlink leaf is not authorized: {self.path}")
			return
		if stat.S_ISLNK(metadata.st_mode):
			raise SymlinkPathError(f"validated path became a symlink: {self.path}")
		if self.path.resolve(strict=True) != self.path:
			raise PathIdentityError(f"validated path no longer resolves in place: {self.path}")

	def unlink_leaf(self) -> None:
		if not self._leaf_symlink or not self._allow_leaf_symlink:
			raise SymlinkPathError(
				f"only an explicitly authorized symlink leaf may be unlinked: {self.path}"
			)
		self.revalidate()
		os.unlink(self.path)

	def remove_tree(self) -> None:
		if (
			self.identity is None
			or self._leaf_symlink
			or not stat.S_ISDIR(self.identity.mode)
		):
			raise UnsafePathError(f"validated path must be a directory: {self.path}")
		self.revalidate()
		shutil.rmtree(self.path)
