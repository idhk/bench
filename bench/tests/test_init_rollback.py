import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from bench.commands.make import init as init_command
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


def test_successful_rollback_still_reports_original_failure_nonzero(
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
    assert not target.exists()
    assert "Removing newly created Bench directory" in result.output


def test_new_nested_root_rollback_removes_owned_parent_directories(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    first_parent = test_root / "new-parent"
    target = first_parent / "nested-parent" / "new-bench"
    partial = target / "partial.txt"
    _assert_test_owned(test_root, target, strict=False)

    def failing_init(actual_target):
        assert actual_target.is_dir()
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert result.exit_code != 0
    assert result.exception is failure
    assert not target.exists()
    assert not first_parent.exists()
    assert "Removed 2 newly created parent directories" in result.output


def test_nonzero_system_exit_rolls_back_new_root_and_preserves_exit_code(
    tmp_path, monkeypatch
):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "system-exit-bench"
    partial = target / "partial.txt"

    def failing_init(actual_target):
        _write_text(test_root, partial, "partial")

    failure, result = _invoke_with_system_exit(
        monkeypatch, target, failing_init, 167
    )

    assert result.exit_code == 167
    assert result.exception is failure
    assert failure.code == 167
    assert not target.exists()


def test_nonzero_system_exit_preserves_preexisting_root(tmp_path, monkeypatch):
    test_root = tmp_path.resolve(strict=True)
    target = test_root / "existing-system-exit-bench"
    sentinel = target / "sentinel.txt"
    created = target / "created-during-init.txt"
    _mkdir(test_root, target)
    _write_text(test_root, sentinel, "keep")

    def failing_init(_actual_target):
        _write_text(test_root, created, "partial")

    failure, result = _invoke_with_system_exit(
        monkeypatch, target, failing_init, 167
    )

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

    failure, result = _invoke_with_system_exit(
        monkeypatch, target, failing_init, code
    )

    assert result.exit_code == 1
    assert result.exception is failure
    assert failure.code == 1
    assert not target.exists()
    _assert_note_or_output(failure, result, "normalized to exit code 1")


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

    failure, result = _invoke_with_failure(
        monkeypatch, target, failing_init, answer=""
    )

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
    partial = target / "partial.txt"

    def failing_init(actual_target):
        if not actual_target.exists():
            _mkdir(test_root, actual_target)
        _write_text(test_root, partial, "partial")

    def fail_rollback(_target):
        raise OSError("controlled rollback failure")

    monkeypatch.setattr(SafePath, "remove_tree", fail_rollback)
    failure, result = _invoke_with_failure(monkeypatch, target, failing_init)

    assert target.is_dir()
    assert partial.read_text(encoding="utf-8") == "partial"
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
