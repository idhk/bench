import errno
import multiprocessing
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from bench.utils import files
from bench.utils.files import (
	BenchFileLock,
	BenchFileLockTimeout,
	UnsafeFileTargetError,
	atomic_write_text,
)


def _assert_contained(test_root, candidate, *, strict=False):
	canonical_root = test_root.resolve(strict=True)
	canonical_candidate = candidate.resolve(strict=strict)
	assert canonical_candidate.is_relative_to(canonical_root)
	return canonical_candidate


def _acquire_lock_in_child(connection, bench_path, name, timeout, location):
	started = time.monotonic()
	try:
		with BenchFileLock(
			bench_path, name, timeout=timeout, location=location
		):
			connection.send(("acquired", time.monotonic() - started))
	except BenchFileLockTimeout as error:
		connection.send(
			(
				"timeout",
				time.monotonic() - started,
				error.timeout,
				str(error),
			)
		)
	finally:
		connection.close()


def _run_lock_child(bench_path, name, timeout, *, location="sites"):
	context = multiprocessing.get_context("spawn")
	receiver, sender = context.Pipe(duplex=False)
	process = context.Process(
		target=_acquire_lock_in_child,
		args=(sender, str(bench_path), name, timeout, location),
	)
	process.start()
	sender.close()
	try:
		assert receiver.poll(5), "child lock process did not report within five seconds"
		result = receiver.recv()
		process.join(5)
		assert process.exitcode == 0
		return result
	finally:
		receiver.close()
		if process.is_alive():
			process.terminate()
			process.join(5)


def test_atomic_write_text_publishes_complete_new_file_with_explicit_mode(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)

	atomic_write_text(target, "complete state\n", mode=0o640)

	_assert_contained(test_root, target, strict=True)
	assert target.read_text(encoding="utf-8") == "complete state\n"
	assert stat.S_IMODE(target.stat().st_mode) == 0o640
	assert list(test_root.iterdir()) == [target]


def test_atomic_write_text_preserves_existing_regular_file_mode(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	target.write_text("old state", encoding="utf-8")
	_assert_contained(test_root, target, strict=True)
	target.chmod(0o604)

	atomic_write_text(target, "new state", mode=0o777)

	assert target.read_text(encoding="utf-8") == "new state"
	assert stat.S_IMODE(target.stat().st_mode) == 0o604


@pytest.mark.parametrize("existing_target", [False, True])
def test_atomic_write_text_uses_path_chmod_when_fchmod_is_unavailable(
	tmp_path, monkeypatch, existing_target
):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	if existing_target:
		target.write_text("old state", encoding="utf-8")
		_assert_contained(test_root, target, strict=True)
		target.chmod(0o604)
	expected_mode = 0o604 if existing_target else 0o640
	monkeypatch.delattr(files.os, "fchmod", raising=False)

	atomic_write_text(target, "published state", mode=0o640)

	_assert_contained(test_root, target, strict=True)
	assert target.read_text(encoding="utf-8") == "published state"
	assert stat.S_IMODE(target.stat().st_mode) == expected_mode
	assert list(test_root.iterdir()) == [target]


def test_atomic_write_text_requires_mode_for_new_file(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)

	with pytest.raises(ValueError, match="mode is required"):
		atomic_write_text(target, "state")

	assert not target.exists()
	assert not list(test_root.iterdir())


def test_atomic_write_text_rejects_symlink_target(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	referent = test_root / "referent.txt"
	target = test_root / "state.txt"
	_assert_contained(test_root, referent)
	referent.write_text("referent state", encoding="utf-8")
	_assert_contained(test_root, target)
	target.symlink_to(referent)

	with pytest.raises(UnsafeFileTargetError):
		atomic_write_text(target, "replacement")

	assert referent.read_text(encoding="utf-8") == "referent state"
	assert target.is_symlink()


def test_atomic_write_text_rejects_non_regular_target(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	target.mkdir()

	with pytest.raises(UnsafeFileTargetError):
		atomic_write_text(target, "replacement")

	assert target.is_dir()


def test_atomic_write_text_replace_failure_preserves_target_and_cleans_temp(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	target.write_text("published state", encoding="utf-8")
	_assert_contained(test_root, target, strict=True)

	def fail_replace(source, destination):
		_assert_contained(test_root, source, strict=True)
		assert Path(destination).resolve(strict=True) == target.resolve(strict=True)
		raise OSError("injected replacement failure")

	monkeypatch.setattr(files.os, "replace", fail_replace)
	with pytest.raises(OSError, match="injected replacement failure"):
		atomic_write_text(target, "unpublished state")

	assert target.read_text(encoding="utf-8") == "published state"
	assert list(test_root.iterdir()) == [target]


def test_atomic_write_text_rejects_target_replaced_after_initial_snapshot(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	replacement = test_root / "replacement.txt"
	sibling = test_root / "preserve.txt"
	_assert_contained(test_root, target)
	target.write_text("original state", encoding="utf-8")
	_assert_contained(test_root, replacement)
	replacement.write_text("replacement state", encoding="utf-8")
	_assert_contained(test_root, sibling)
	sibling.write_text("preserve me", encoding="utf-8")
	real_fsync = os.fsync
	real_replace = os.replace
	target_replaced = False

	def replace_target_after_temp_fsync(file_descriptor):
		nonlocal target_replaced
		result = real_fsync(file_descriptor)
		if not target_replaced and stat.S_ISREG(os.fstat(file_descriptor).st_mode):
			_assert_contained(test_root, replacement, strict=True)
			_assert_contained(test_root, target, strict=True)
			real_replace(replacement, target)
			target_replaced = True
		return result

	monkeypatch.setattr(files.os, "fsync", replace_target_after_temp_fsync)
	with pytest.raises(UnsafeFileTargetError, match="target changed"):
		atomic_write_text(target, "unpublished state")

	assert target_replaced
	assert target.read_text(encoding="utf-8") == "replacement state"
	assert sibling.read_text(encoding="utf-8") == "preserve me"
	assert sorted(path.name for path in test_root.iterdir()) == [
		"preserve.txt",
		"state.txt",
	]


def test_atomic_write_text_uses_same_directory_replace_and_fsyncs(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	replace_sources = []
	fsync_modes = []
	real_replace = os.replace
	real_fsync = os.fsync

	def record_replace(source, destination):
		source = _assert_contained(test_root, source, strict=True)
		replace_sources.append(source)
		return real_replace(source, destination)

	def record_fsync(file_descriptor):
		fsync_modes.append(os.fstat(file_descriptor).st_mode)
		return real_fsync(file_descriptor)

	monkeypatch.setattr(files.os, "replace", record_replace)
	monkeypatch.setattr(files.os, "fsync", record_fsync)

	atomic_write_text(target, "durable state", mode=0o600)

	assert replace_sources[0].parent == target.parent.resolve(strict=True)
	assert any(stat.S_ISREG(mode) for mode in fsync_modes)
	assert any(stat.S_ISDIR(mode) for mode in fsync_modes)


def test_atomic_write_text_publishes_on_windows_without_opening_directory(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "state.txt"
	_assert_contained(test_root, target)
	real_open = os.open
	directory_opens = []

	def reject_directory_open(path, flags, mode=0o777, *, dir_fd=None):
		if Path(path) == test_root:
			directory_opens.append(Path(path))
			raise OSError(errno.EACCES, "Windows cannot open a directory this way")
		if dir_fd is None:
			return real_open(path, flags, mode)
		return real_open(path, flags, mode, dir_fd=dir_fd)

	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setattr(files.os, "open", reject_directory_open)

	atomic_write_text(target, "published state", mode=0o640)

	_assert_contained(test_root, target, strict=True)
	assert target.read_text(encoding="utf-8") == "published state"
	assert stat.S_IMODE(target.stat().st_mode) == 0o640
	assert directory_opens == []
	assert list(test_root.iterdir()) == [target]


def test_fsync_directory_on_posix_propagates_open_permission_error(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)

	def deny_open(directory, flags):
		assert Path(directory) == test_root
		raise OSError(errno.EACCES, "injected directory permission failure")

	monkeypatch.setattr(sys, "platform", "linux")
	monkeypatch.setattr(files.os, "open", deny_open)
	with pytest.raises(OSError) as failure:
		files.fsync_directory(test_root)

	assert failure.value.errno == errno.EACCES


def test_fsync_directory_propagates_bad_descriptor_error(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	seen_descriptors = []

	def fail_fsync(file_descriptor):
		seen_descriptors.append(file_descriptor)
		assert stat.S_ISDIR(os.fstat(file_descriptor).st_mode)
		raise OSError(errno.EBADF, "injected bad descriptor failure")

	monkeypatch.setattr(files.os, "fsync", fail_fsync)
	with pytest.raises(OSError) as failure:
		files.fsync_directory(test_root)

	assert failure.value.errno == errno.EBADF
	assert len(seen_descriptors) == 1
	with pytest.raises(OSError) as closed_descriptor:
		os.fstat(seen_descriptors[0])
	assert closed_descriptor.value.errno == errno.EBADF


@pytest.mark.parametrize(
	"error_number", sorted({errno.EINVAL, getattr(errno, "ENOTSUP", errno.EINVAL)})
)
def test_fsync_directory_allows_explicitly_unsupported_errors(
	tmp_path, monkeypatch, error_number
):
	test_root = tmp_path.resolve(strict=True)

	def unsupported_fsync(file_descriptor):
		assert stat.S_ISDIR(os.fstat(file_descriptor).st_mode)
		raise OSError(error_number, "injected unsupported directory fsync")

	monkeypatch.setattr(files.os, "fsync", unsupported_fsync)

	files.fsync_directory(test_root)


def test_bench_file_lock_uses_canonical_bench_and_persistent_inode(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	_assert_contained(test_root, bench_path)
	bench_path.mkdir()
	_assert_contained(test_root, sites_path)
	sites_path.mkdir()
	bench_alias = bench_path / ".." / bench_path.name

	lock = BenchFileLock(bench_alias, ".state.lock", timeout=0.2)
	assert lock.location == "sites"
	assert lock.lock_directory == sites_path.resolve(strict=True)
	with pytest.raises(RuntimeError, match="not acquired"):
		lock.revalidate()
	with lock as acquired:
		assert acquired is lock
		assert lock.locked
		assert lock.bench_path == bench_path.resolve(strict=True)
		_assert_contained(test_root, lock.lock_path, strict=True)
		locked_inode = lock.lock_path.stat().st_ino
		lock.revalidate()

	assert not lock.locked
	with pytest.raises(RuntimeError, match="not acquired"):
		lock.revalidate()
	assert lock.lock_path.exists()
	assert lock.lock_path.stat().st_ino == locked_inode


@pytest.mark.skipif(os.name != "posix", reason="cross-process backend tested on POSIX")
def test_bench_file_lock_times_out_cross_process_and_releases(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	_assert_contained(test_root, bench_path)
	bench_path.mkdir()
	_assert_contained(test_root, sites_path)
	sites_path.mkdir()
	name = ".state.lock"

	with BenchFileLock(bench_path, name, timeout=0.5) as held_lock:
		_assert_contained(test_root, held_lock.lock_path, strict=True)
		result = _run_lock_child(bench_path, name, 0.15)

	assert result[0] == "timeout"
	assert result[1] >= 0.1
	assert result[1] < 0.75
	assert result[2] == 0.15
	assert "timed out" in result[3]

	result = _run_lock_child(bench_path, name, 0.5)
	assert result[0] == "acquired"
	_assert_contained(test_root, sites_path / name, strict=True)


@pytest.mark.skipif(
	os.name != "posix",
	reason="root lock cross-process behavior NOT TESTED on Windows",
)
def test_bench_file_lock_at_root_survives_sites_replacement(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	retired_sites_path = bench_path / "sites-retired"
	_assert_contained(test_root, bench_path)
	bench_path.mkdir()
	_assert_contained(test_root, sites_path)
	sites_path.mkdir()
	name = ".state.lock"

	with BenchFileLock(
		bench_path, name, timeout=0.5, location="root"
	) as held_lock:
		assert held_lock.lock_path == bench_path / name
		lock_inode = held_lock.lock_path.stat().st_ino
		held_lock.revalidate()

		sites_path.rename(retired_sites_path)
		sites_path.mkdir()

		assert held_lock.lock_path.stat().st_ino == lock_inode
		held_lock.revalidate()
		result = _run_lock_child(
			bench_path, name, 0.15, location="root"
		)

	assert result[0] == "timeout"
	assert held_lock.lock_path.stat().st_ino == lock_inode
	result = _run_lock_child(bench_path, name, 0.5, location="root")
	assert result[0] == "acquired"


@pytest.mark.parametrize(
	"name",
	["", ".", "..", "../escape", "nested/name", r"nested\name", "/absolute", "bad\0name"],
)
def test_bench_file_lock_rejects_non_component_names(tmp_path, name):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	_assert_contained(test_root, bench_path)
	bench_path.mkdir()
	_assert_contained(test_root, sites_path)
	sites_path.mkdir()

	with pytest.raises(ValueError, match="one path component"):
		BenchFileLock(bench_path, name, timeout=0.1)


def test_bench_file_lock_rejects_symlink_inode(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	_assert_contained(test_root, bench_path)
	bench_path.mkdir()
	_assert_contained(test_root, sites_path)
	sites_path.mkdir()
	referent = sites_path / "referent.lock"
	lock_path = sites_path / ".state.lock"
	_assert_contained(test_root, referent)
	referent.write_text("", encoding="utf-8")
	_assert_contained(test_root, lock_path)
	lock_path.symlink_to(referent)

	with pytest.raises(UnsafeFileTargetError, match="stable regular file"):
		with BenchFileLock(bench_path, lock_path.name, timeout=0.1):
			pass

	assert lock_path.is_symlink()
	assert referent.exists()


@pytest.mark.parametrize("replacement_kind", ["missing", "regular", "symlink"])
def test_bench_file_lock_revalidate_rejects_unlinked_or_replaced_path(
	tmp_path, replacement_kind
):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	bench_path.mkdir()
	sites_path.mkdir()
	lock = BenchFileLock(bench_path, ".state.lock", timeout=0.1)
	lock.acquire()
	try:
		lock.lock_path.unlink()
		if replacement_kind == "regular":
			lock.lock_path.write_text("replacement", encoding="utf-8")
		elif replacement_kind == "symlink":
			referent = sites_path / "replacement.lock"
			referent.write_text("replacement", encoding="utf-8")
			lock.lock_path.symlink_to(referent)

		with pytest.raises(UnsafeFileTargetError, match="stable regular file"):
			lock.revalidate()
	finally:
		lock.release()

	assert not lock.locked


def test_bench_file_lock_revalidate_rejects_lock_directory_replacement(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	sites_path = bench_path / "sites"
	retired_sites_path = bench_path / "sites-retired"
	bench_path.mkdir()
	sites_path.mkdir()
	lock = BenchFileLock(bench_path, ".state.lock", timeout=0.1)
	lock.acquire()
	try:
		sites_path.rename(retired_sites_path)
		sites_path.mkdir()

		with pytest.raises(UnsafeFileTargetError, match="directory identity changed"):
			lock.revalidate()
	finally:
		lock.release()

	assert not lock.locked


@pytest.mark.parametrize(
	("location", "error_type"),
	[(None, TypeError), (True, TypeError), ("cache", ValueError)],
)
def test_bench_file_lock_rejects_invalid_location_before_path_work(
	tmp_path, location, error_type
):
	test_root = tmp_path.resolve(strict=True)
	missing_bench = test_root / "missing-bench"
	_assert_contained(test_root, missing_bench)

	with pytest.raises(error_type):
		BenchFileLock(
			missing_bench,
			".state.lock",
			timeout=0.1,
			location=location,
		)

	assert not missing_bench.exists()


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), float("-inf")])
def test_bench_file_lock_rejects_non_finite_timeout_before_path_work(tmp_path, timeout):
	test_root = tmp_path.resolve(strict=True)
	missing_bench = test_root / "missing-bench"
	_assert_contained(test_root, missing_bench)

	with pytest.raises(ValueError, match="finite"):
		BenchFileLock(missing_bench, ".state.lock", timeout=timeout)

	assert not missing_bench.exists()


@pytest.mark.parametrize(
	("timeout", "error_type"),
	[(True, TypeError), ("1", TypeError), (-0.1, ValueError)],
)
def test_bench_file_lock_preserves_timeout_type_and_negative_contract(
	tmp_path, timeout, error_type
):
	test_root = tmp_path.resolve(strict=True)
	missing_bench = test_root / "missing-bench"
	_assert_contained(test_root, missing_bench)

	with pytest.raises(error_type):
		BenchFileLock(missing_bench, ".state.lock", timeout=timeout)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory descriptor semantics")
def test_wsl_lock_never_creates_file_in_distinct_lowercase_directory(tmp_path, monkeypatch):
	from types import SimpleNamespace

	monkeypatch.chdir(tmp_path)
	original = Path("Bench")
	other = Path("bench")
	original.mkdir()
	if other.exists():
		pytest.skip("requires case-sensitive storage")
	other.mkdir()
	monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(release="microsoft-WSL2"))
	fd = files.open_lock_file(original / "test.lock", os.O_RDWR | os.O_CREAT)
	os.close(fd)
	assert (original / "test.lock").is_file()
	assert not (other / "test.lock").exists()
