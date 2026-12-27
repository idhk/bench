import os
import stat
import unicodedata
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import bench.commands.make as make_commands
from bench.commands.make import (
    _AmbiguousInitLockError,
    _InitTargetLock,
    _InitTargetLockTimeout,
    _UnsafeInitLockError,
    init as init_command,
)
from bench.utils.paths import SafePath, SymlinkPathError


def _assert_test_owned(test_root: Path, candidate: Path, *, strict: bool) -> Path:
    test_root = test_root.resolve(strict=True)
    resolved = candidate.resolve(strict=strict)
    print(f"test-owned root: {test_root}")
    assert resolved.is_relative_to(test_root)
    return resolved


def _mkdir(test_root: Path, path: Path) -> None:
    _assert_test_owned(test_root, path, strict=False)
    path.mkdir()


def _write_text(test_root: Path, path: Path, content: str) -> None:
    _assert_test_owned(test_root, path, strict=False)
    path.write_text(content, encoding="utf-8")


def _rename(test_root: Path, source: Path, destination: Path) -> None:
    _assert_test_owned(test_root, source, strict=True)
    _assert_test_owned(test_root, destination, strict=False)
    source.rename(destination)


def _symlink_directory(test_root: Path, link: Path, target: Path) -> None:
    _assert_test_owned(test_root, link, strict=False)
    _assert_test_owned(test_root, target, strict=True)
    link.symlink_to(target, target_is_directory=True)


def _invoke_with_failure(monkeypatch, target: Path, failing_init, *, answer="y\n"):
    failure = RuntimeError("controlled initialization failure")

    def raise_failure(path, **_kwargs):
        failing_init(Path(path))
        raise failure

    monkeypatch.setattr("bench.utils.system.init", raise_failure)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input=answer,
    )
    return failure, result


def _invoke_with_system_exit(
    monkeypatch, target: Path, failing_init, code, *, answer="y\n"
):
    failure = SystemExit(code)

    def raise_failure(path, **_kwargs):
        failing_init(Path(path))
        raise failure

    monkeypatch.setattr("bench.utils.system.init", raise_failure)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input=answer,
    )
    return failure, result


def _assert_note_or_output(failure, result, text):
    notes = getattr(failure, "__notes__", ())
    assert any(text in note for note in notes) or text in result.output


def _run_locked_init_process(
    role,
    test_root,
    target,
    started,
    entered,
    release_first,
    results,
):
    import bench.utils.system as system_utils

    test_root = Path(test_root)
    target = Path(target)

    def controlled_init(actual_target, **_kwargs):
        actual_target = Path(actual_target)
        if role == "first":
            _write_text(test_root, actual_target / "first-partial.txt", "partial")
            entered.set()
            if not release_first.wait(10):
                raise RuntimeError("test coordination timed out")
            raise RuntimeError("controlled first initialization failure")

        entered.set()
        _write_text(test_root, actual_target / "second-sentinel.txt", "keep")

    system_utils.init = controlled_init
    started.set()
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input="y\n",
    )
    results.put((role, result.exit_code, type(result.exception).__name__))


def _write_external_sentinel(test_root, sentinel):
    _write_text(Path(test_root), Path(sentinel), "external")


def test_init_target_lock_uses_persistent_digest_inode(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "digest-target-name"
    _assert_test_owned(test_root, target, strict=False)
    first_lock = _InitTargetLock(target)
    _assert_test_owned(test_root, first_lock.lock_path, strict=False)

    assert target.name not in first_lock.lock_path.name
    with first_lock:
        first_metadata = first_lock.lock_path.stat()

    assert first_lock.lock_path.is_file()
    second_lock = _InitTargetLock(target)
    assert second_lock.lock_path == first_lock.lock_path
    with second_lock:
        second_metadata = second_lock.lock_path.stat()

    assert (first_metadata.st_dev, first_metadata.st_ino) == (
        second_metadata.st_dev,
        second_metadata.st_ino,
    )


def test_samefile_case_aliases_share_lock_and_timeout_without_mutation(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    canonical_parent = test_root / "CaseAliasParent"
    alias_parent = test_root / "casealiasparent"
    _mkdir(test_root, canonical_parent)
    try:
        aliases_same_parent = os.path.samefile(canonical_parent, alias_parent)
    except FileNotFoundError:
        pytest.skip("temporary filesystem is case-sensitive")
    if not aliases_same_parent:
        pytest.skip("temporary filesystem is case-sensitive")

    canonical_target = canonical_parent / "BenchTarget"
    alias_target = alias_parent / "benchtarget"
    owner = _InitTargetLock(canonical_target)

    with owner:
        contender = _InitTargetLock(alias_target, timeout=0)
        assert os.path.samefile(owner.lock_path, contender.lock_path)
        with pytest.raises(_InitTargetLockTimeout):
            contender.acquire()

    assert not os.path.lexists(canonical_target)
    assert not os.path.lexists(alias_target)


def test_unicode_normalization_aliases_share_lock_name(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    composed = unicodedata.normalize("NFC", "café-bench")
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed

    composed_lock = _InitTargetLock(test_root / composed)
    decomposed_lock = _InitTargetLock(test_root / decomposed)

    assert composed_lock.lock_name == decomposed_lock.lock_name
    assert composed_lock.lock_path == decomposed_lock.lock_path


@pytest.mark.parametrize("component", ["bench.", "bench ", "bench. "])
def test_windows_target_components_reject_trailing_dot_or_space(component):
    with pytest.raises(_UnsafeInitLockError, match="trailing dot or space"):
        make_commands._validate_windows_path_components(("safe", component))


def test_windows_reparse_metadata_is_rejected():
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    metadata = SimpleNamespace(st_file_attributes=reparse_flag)

    assert make_commands._is_windows_reparse_point(metadata)


def test_init_target_lock_times_out_without_entering_target(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "contended-target"
    _assert_test_owned(test_root, target, strict=False)
    owner = _InitTargetLock(target)
    contender = _InitTargetLock(target, timeout=0)

    with owner:
        with pytest.raises(_InitTargetLockTimeout):
            contender.acquire()

    assert not target.exists()


def test_init_target_lock_rejects_nonregular_leaf(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "unsafe-lock-target"
    probe = _InitTargetLock(target)
    _mkdir(test_root, probe.lock_path)

    with pytest.raises(_UnsafeInitLockError, match="regular file"):
        _InitTargetLock(target)


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation is not portable on Windows"
)
def test_init_target_lock_rejects_symlink_leaf(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "symlink-lock-target"
    probe = _InitTargetLock(target)
    referent = test_root / "lock-referent"
    _write_text(test_root, referent, "not a lock")
    _assert_test_owned(test_root, probe.lock_path, strict=False)
    probe.lock_path.symlink_to(referent)

    with pytest.raises(_UnsafeInitLockError, match="regular file"):
        _InitTargetLock(target)


def test_init_target_lock_rejects_multiple_persistent_inodes(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    outer_parent = test_root / "outer-parent"
    inner_parent = outer_parent / "inner-parent"
    target = inner_parent / "bench"
    _assert_test_owned(test_root, target, strict=False)
    outer_lock = _InitTargetLock(target)
    with outer_lock:
        pass
    _mkdir(test_root, outer_parent)
    _mkdir(test_root, inner_parent)
    inner_lock_path = inner_parent / outer_lock.lock_name
    _write_text(test_root, inner_lock_path, "ambiguous")

    with pytest.raises(_AmbiguousInitLockError, match="multiple persistent"):
        _InitTargetLock(target)


def test_init_target_lock_revalidate_rejects_replaced_inode(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "revalidated-target"
    lock = _InitTargetLock(target)

    with lock:
        _assert_test_owned(test_root, lock.lock_path, strict=True)
        lock.lock_path.unlink()
        _write_text(test_root, lock.lock_path, "replacement")
        with pytest.raises(_UnsafeInitLockError, match="identity"):
            lock.revalidate()

    assert not target.exists()


def test_init_target_lock_revalidate_rejects_new_ambiguous_inode(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    outer_parent = test_root / "revalidate-outer"
    inner_parent = outer_parent / "revalidate-inner"
    target = inner_parent / "bench"
    lock = _InitTargetLock(target)

    with lock:
        _mkdir(test_root, outer_parent)
        _mkdir(test_root, inner_parent)
        _write_text(test_root, inner_parent / lock.lock_name, "ambiguous")
        with pytest.raises(_AmbiguousInitLockError, match="multiple persistent"):
            lock.revalidate()


def test_replaced_lock_before_first_existence_check_prevents_target_mutation(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "precheck-lock-replacement-target"
    _assert_test_owned(test_root, target, strict=False)
    original_acquire = _InitTargetLock.acquire
    init_calls = []

    def acquire_then_replace(lock):
        acquired = original_acquire(lock)
        _assert_test_owned(test_root, lock.lock_path, strict=True)
        lock.lock_path.unlink()
        _write_text(test_root, lock.lock_path, "replacement")
        return acquired

    monkeypatch.setattr(_InitTargetLock, "acquire", acquire_then_replace)
    monkeypatch.setattr(
        "bench.utils.system.init", lambda *_args, **_kwargs: init_calls.append(1)
    )

    result = CliRunner().invoke(init_command, ["--ignore-exist", str(target)])

    assert result.exit_code != 0
    assert isinstance(result.exception, _UnsafeInitLockError)
    assert init_calls == []
    assert not os.path.lexists(target)


def test_replaced_lock_before_rollback_preserves_owned_empty_root(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "rollback-lock-replacement-target"
    probe = _InitTargetLock(target)
    failure = RuntimeError("controlled initialization failure")

    def replace_lock_and_fail(_actual_target, **_kwargs):
        _assert_test_owned(test_root, probe.lock_path, strict=True)
        probe.lock_path.unlink()
        _write_text(test_root, probe.lock_path, "replacement")
        raise failure

    monkeypatch.setattr("bench.utils.system.init", replace_lock_and_fail)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input="y\n",
    )

    assert result.exit_code != 0
    assert result.exception is failure
    assert target.is_dir()
    _assert_note_or_output(failure, result, "transaction lock")


@pytest.mark.skipif(os.name != "posix", reason="POSIX process locking test")
def test_concurrent_init_serializes_creation_and_rollback(tmp_path):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "shared-target"
    sentinel = target / "second-sentinel.txt"
    _assert_test_owned(test_root, target, strict=False)
    context = get_context("fork")
    first_started = context.Event()
    first_entered = context.Event()
    second_started = context.Event()
    second_entered = context.Event()
    release_first = context.Event()
    results = context.Queue()
    first = context.Process(
        target=_run_locked_init_process,
        args=(
            "first",
            test_root,
            target,
            first_started,
            first_entered,
            release_first,
            results,
        ),
    )
    second = context.Process(
        target=_run_locked_init_process,
        args=(
            "second",
            test_root,
            target,
            second_started,
            second_entered,
            release_first,
            results,
        ),
    )

    try:
        first.start()
        assert first_started.wait(5)
        assert first_entered.wait(5)
        second.start()
        assert second_started.wait(5)
        assert not second_entered.wait(0.4)
        release_first.set()
        assert second_entered.wait(10)
        first.join(10)
        second.join(10)
        assert not first.is_alive()
        assert not second.is_alive()
    finally:
        release_first.set()
        for process in (first, second):
            if process.is_alive():
                process.terminate()
                process.join(5)

    outcomes = {results.get(timeout=2) for _index in range(2)}
    assert ("first", 1, "RuntimeError") in outcomes
    assert ("second", 0, "NoneType") in outcomes
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_init_rollback_preserves_preexisting_files_and_original_failure(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "existing-bench"
    _mkdir(test_root, target)
    sentinel = target / "sentinel.txt"
    _write_text(test_root, sentinel, "keep")
    created = target / "created-during-init.txt"

    def failing_init(_target):
        _write_text(test_root, created, "partial")

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert target.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert created.read_text(encoding="utf-8") == "partial"
    assert result.exit_code != 0
    assert result.exception is failure
    assert "Rollback incomplete" in result.output
    assert "pre-existing Bench directory" in result.output
    _assert_note_or_output(failure, result, "pre-existing Bench root")


def test_init_rollback_preserves_preexisting_empty_root(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "empty-existing-bench"
    _mkdir(test_root, target)

    failure, result = _invoke_with_failure(monkeypatch, target, lambda _target: None)

    assert target.is_dir()
    assert list(target.iterdir()) == []
    assert result.exit_code != 0
    assert result.exception is failure
    assert "preserving pre-existing Bench directory" in result.output


def test_nonempty_new_root_is_preserved_with_original_failure_nonzero(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "new-bench"
    partial = target / "partial.txt"

    def failing_init(actual_target):
        if not actual_target.exists():
            _mkdir(test_root, actual_target)
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert result.exit_code != 0
    assert result.exception is failure
    assert target.is_dir()
    assert partial.read_text(encoding="utf-8") == "partial"
    assert "Rollback incomplete" in result.output
    _assert_note_or_output(failure, result, "Rollback incomplete")


def test_empty_new_nested_root_rollback_removes_owned_directories_with_rmdir(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    first_parent = test_root / "new-parent"
    target = first_parent / "nested-parent" / "new-bench"
    _assert_test_owned(test_root, target, strict=False)

    def failing_init(actual_target):
        assert actual_target.is_dir()

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert result.exit_code != 0
    assert result.exception is failure
    assert not target.exists()
    assert not first_parent.exists()
    assert "Removed 3 entries created by this init" in result.output


@pytest.mark.skipif(os.name != "posix", reason="external writer process test")
def test_external_writer_sentinel_prevents_new_root_rollback(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "external-writer-bench"
    sentinel = target / "external-sentinel.txt"
    context = get_context("fork")

    def failing_init(_actual_target):
        writer = context.Process(
            target=_write_external_sentinel,
            args=(test_root, sentinel),
        )
        writer.start()
        writer.join(5)
        assert writer.exitcode == 0

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert result.exit_code != 0
    assert result.exception is failure
    assert sentinel.read_text(encoding="utf-8") == "external"
    assert "Rollback incomplete" in result.output


def test_identity_swap_after_revalidate_preserves_replacement(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "post-revalidate-replacement"
    original_root = test_root / "post-revalidate-original"
    failure = RuntimeError("controlled initialization failure")
    original_revalidate = SafePath.revalidate
    swapped = False

    def revalidate_then_swap(safe_path):
        nonlocal swapped
        original_revalidate(safe_path)
        if not swapped and safe_path.identity is not None and safe_path.path == target:
            swapped = True
            _rename(test_root, target, original_root)
            _mkdir(test_root, target)

    def failing_init(_actual_target, **_kwargs):
        raise failure

    monkeypatch.setattr(SafePath, "revalidate", revalidate_then_swap)
    monkeypatch.setattr("bench.utils.system.init", failing_init)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input="y\n",
    )

    assert swapped
    assert result.exit_code != 0
    assert result.exception is failure
    assert target.is_dir()
    assert original_root.is_dir()
    assert "Rollback incomplete" in result.output


def test_nonzero_system_exit_rolls_back_new_root_and_preserves_exit_code(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "system-exit-bench"
    partial = target / "partial.txt"

    def failing_init(actual_target):
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_system_exit(monkeypatch, target, failing_init, 167)

    assert result.exit_code == 167
    assert result.exception is failure
    assert failure.code == 167
    assert partial.read_text(encoding="utf-8") == "partial"
    assert "Rollback incomplete" in result.output


def test_nonzero_system_exit_preserves_preexisting_root(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "existing-system-exit-bench"
    sentinel = target / "sentinel.txt"
    created = target / "created-during-init.txt"
    _mkdir(test_root, target)
    _write_text(test_root, sentinel, "keep")

    def failing_init(_actual_target):
        _write_text(test_root, created, "partial")

    failure, result = _invoke_with_system_exit(monkeypatch, target, failing_init, 167)

    assert result.exit_code == 167
    assert result.exception is failure
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert created.read_text(encoding="utf-8") == "partial"
    assert "preserving pre-existing Bench directory" in result.output


@pytest.mark.parametrize("code", [0, None])
def test_success_system_exit_is_normalized_to_failure_after_partial_init(
    tmp_path, monkeypatch, code
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / f"zero-system-exit-{code}"
    partial = target / "partial.txt"

    def failing_init(_actual_target):
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_system_exit(monkeypatch, target, failing_init, code)

    assert result.exit_code == 1
    assert result.exception is failure
    assert failure.code == 1
    assert partial.read_text(encoding="utf-8") == "partial"
    assert "Rollback incomplete" in result.output
    _assert_note_or_output(failure, result, "normalized to exit code 1")


def test_setup_failure_rolls_back_owned_empty_parent(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    first_parent = test_root / "first-parent"
    failing_parent = first_parent / "failing-parent"
    target = failing_parent / "bench"
    _assert_test_owned(test_root, target, strict=False)
    original_mkdir = os.mkdir
    failure = OSError("controlled parent setup failure")

    def controlled_mkdir(path, *args, **kwargs):
        if Path(path) == failing_parent:
            raise failure
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", controlled_mkdir)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "bench.utils.system.init",
        lambda *_args, **_kwargs: pytest.fail("system init must not run"),
    )
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input="y\n",
    )

    assert result.exit_code != 0
    assert result.exception is failure
    assert not first_parent.exists()
    assert "Removed 1 entry" in result.output


def test_setup_failure_preserves_unknown_parent_content(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    first_parent = test_root / "first-parent-with-unknown"
    failing_parent = first_parent / "failing-parent"
    target = failing_parent / "bench"
    unknown = first_parent / "unknown.txt"
    _assert_test_owned(test_root, target, strict=False)
    original_mkdir = os.mkdir
    failure = OSError("controlled parent setup failure")

    def controlled_mkdir(path, *args, **kwargs):
        if Path(path) == failing_parent:
            _write_text(test_root, unknown, "preserve")
            raise failure
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", controlled_mkdir)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        "bench.utils.system.init",
        lambda *_args, **_kwargs: pytest.fail("system init must not run"),
    )
    result = CliRunner().invoke(
        init_command,
        ["--ignore-exist", str(target)],
        input="y\n",
    )

    assert result.exit_code != 0
    assert result.exception is failure
    assert unknown.read_text(encoding="utf-8") == "preserve"
    assert "Rollback incomplete" in result.output
    _assert_note_or_output(failure, result, "Rollback incomplete")


def test_declined_rollback_preserves_partial_state_and_original_failure(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "declined-bench"
    partial = target / "partial.txt"

    def failing_init(actual_target):
        if not actual_target.exists():
            _mkdir(test_root, actual_target)
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_failure(
        monkeypatch, target, failing_init, answer="n\n"
    )

    assert target.is_dir()
    assert partial.read_text(encoding="utf-8") == "partial"
    assert result.exit_code != 0
    assert result.exception is failure
    assert "Rollback declined" in result.output
    _assert_note_or_output(failure, result, "declined")


def test_confirmation_failure_preserves_partial_state_and_original_failure(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "unconfirmed-bench"
    partial = target / "partial.txt"

    def failing_init(actual_target):
        if not actual_target.exists():
            _mkdir(test_root, actual_target)
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init, answer="")

    assert target.is_dir()
    assert partial.read_text(encoding="utf-8") == "partial"
    assert result.exit_code != 0
    assert result.exception is failure
    assert "Rollback was not confirmed" in result.output
    _assert_note_or_output(failure, result, "Rollback confirmation failed")


def test_replaced_new_root_identity_is_preserved_and_original_failure_wins(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "replaced-bench"
    original_root = test_root / "original-bench-root"
    unknown = target / "unknown.txt"

    def failing_init(actual_target):
        if not actual_target.exists():
            _mkdir(test_root, actual_target)
        _rename(test_root, actual_target, original_root)
        _mkdir(test_root, actual_target)
        _write_text(test_root, unknown, "preserve")

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert target.is_dir()
    assert original_root.is_dir()
    assert unknown.read_text(encoding="utf-8") == "preserve"
    assert result.exit_code != 0
    assert result.exception is failure
    assert "Rollback incomplete" in result.output
    notes = getattr(failure, "__notes__", ())
    assert (
        any("identity" in note or "appeared" in note for note in notes)
        or "identity" in result.output
        or "appeared" in result.output
    )


def test_rollback_failure_does_not_replace_initialization_failure(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "rollback-failure-bench"
    rollback_failure = OSError("controlled rollback failure")
    original_rmdir = os.rmdir

    def fail_target_rmdir(path, *args, **kwargs):
        if Path(path) == target:
            raise rollback_failure
        return original_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", fail_target_rmdir)
    failure, result = _invoke_with_failure(monkeypatch, target, lambda _target: None)

    assert target.is_dir()
    assert result.exit_code != 0
    assert result.exception is failure
    assert "Rollback incomplete" in result.output
    _assert_note_or_output(failure, result, "controlled rollback failure")


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation is not portable on Windows"
)
def test_init_rejects_symlink_leaf_before_system_init(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    real_target = test_root / "real-bench"
    alias = test_root / "bench-alias"
    _mkdir(test_root, real_target)
    _symlink_directory(test_root, alias, real_target)
    calls = []
    monkeypatch.setattr(
        "bench.utils.system.init", lambda *_args, **_kwargs: calls.append(1)
    )

    result = CliRunner().invoke(init_command, ["--ignore-exist", str(alias)])

    assert result.exit_code != 0
    assert isinstance(result.exception, SymlinkPathError)
    assert calls == []
    assert real_target.is_dir()
    assert alias.is_symlink()


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation is not portable on Windows"
)
def test_init_rejects_symlink_ancestor_before_system_init(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    real_parent = test_root / "real-parent"
    alias = test_root / "parent-alias"
    _mkdir(test_root, real_parent)
    _symlink_directory(test_root, alias, real_parent)
    target = alias / "bench"
    _assert_test_owned(test_root, target, strict=False)
    calls = []
    monkeypatch.setattr(
        "bench.utils.system.init", lambda *_args, **_kwargs: calls.append(1)
    )

    result = CliRunner().invoke(init_command, ["--ignore-exist", str(target)])

    assert result.exit_code != 0
    assert isinstance(result.exception, SymlinkPathError)
    assert calls == []
    assert not (real_parent / "bench").exists()


def test_existing_target_without_ignore_is_left_unchanged(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "existing-bench"
    sentinel = target / "sentinel.txt"
    _mkdir(test_root, target)
    _write_text(test_root, sentinel, "keep")
    calls = []
    monkeypatch.setattr(
        "bench.utils.system.init", lambda *_args, **_kwargs: calls.append(1)
    )

    result = CliRunner().invoke(init_command, [str(target)])

    assert result.exit_code == 0
    assert calls == []
    assert sentinel.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize(
    ("option", "populated", "preserved"),
    [("--rollback", False, False), ("--rollback", True, True), ("--no-rollback", False, True)],
)
def test_explicit_rollback_respects_ownership(tmp_path, monkeypatch, option, populated, preserved):
    target = tmp_path / "new-bench"
    failure = RuntimeError("controlled initialization failure")

    def fail(path, **kwargs):
        if populated:
            (Path(path) / "keep").write_text("data")
        raise failure

    monkeypatch.setattr("bench.utils.system.init", fail)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr("click.confirm", lambda *a, **kw: pytest.fail("unexpected prompt"))
    result = CliRunner().invoke(init_command, [option, str(target)])
    assert result.exception is failure
    assert target.exists() is preserved
    if populated:
        assert (target / "keep").read_text() == "data"
