import os
from pathlib import Path

import pytest

import bench.bench as bench_module
from bench.bench import Bench
from bench.exceptions import ValidationError
from bench.utils.paths import PathIdentityError, SafePath, SymlinkPathError


def _assert_contained(test_root, candidate, *, strict=True):
	canonical_root = test_root.resolve(strict=True)
	canonical_candidate = Path(candidate).resolve(strict=strict)
	assert canonical_candidate.is_relative_to(canonical_root)
	return canonical_candidate


def _make_bench(test_root, name="bench"):
	bench_root = test_root / name
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		path = bench_root / relative
		_assert_contained(test_root, path, strict=False)
		path.mkdir(parents=True, exist_ok=True)
	return bench_root


def _add_site(test_root, bench_root, site="site-a.local"):
	config = bench_root / "sites" / site / "site_config.json"
	_assert_contained(test_root, config, strict=False)
	config.parent.mkdir(parents=True, exist_ok=True)
	config.write_text("{}", encoding="utf-8")
	return config


@pytest.mark.parametrize("spelling", ["absolute", "relative", "dotdot", "trailing"])
def test_sites_are_discovered_from_constructed_target_not_current_cwd(
	tmp_path, monkeypatch, spelling
):
	test_root = tmp_path.resolve(strict=True)
	target_parent = test_root / "targets"
	target_parent.mkdir()
	bench_root = _make_bench(target_parent)
	_add_site(test_root, bench_root)
	external_cwd = test_root / "external"
	external_cwd.mkdir()
	monkeypatch.chdir(external_cwd)

	if spelling == "absolute":
		argument = str(bench_root)
	elif spelling == "relative":
		argument = os.path.relpath(bench_root, external_cwd)
	elif spelling == "dotdot":
		argument = os.path.join(
			os.path.relpath(bench_root.parent, external_cwd),
			"unused",
			"..",
			bench_root.name,
		)
	else:
		argument = f"{bench_root}{os.sep}"

	bench = Bench(argument)
	second_cwd = test_root / "second-cwd"
	second_cwd.mkdir()
	monkeypatch.chdir(second_cwd)

	assert bench.name == argument
	assert bench.sites == ["site-a.local"]


def test_drop_refuses_nonempty_target_before_any_teardown(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_bench(test_root)
	_add_site(test_root, bench_root)
	bench = Bench(str(bench_root))
	calls = []
	monkeypatch.setattr(bench.teardown, "backups", lambda *_args, **_kwargs: calls.append("backups"))
	monkeypatch.setattr(bench.teardown, "dirs", lambda *_args, **_kwargs: calls.append("dirs"))

	with pytest.raises(ValidationError, match="non-empty"):
		bench.drop()

	assert calls == []
	assert _assert_contained(test_root, bench_root).is_dir()


def test_drop_rechecks_sites_at_the_final_mutation_seam(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_bench(test_root)
	bench = Bench(str(bench_root))
	assert bench.sites == []

	def add_site_during_teardown(*_args, **_kwargs):
		_add_site(test_root, bench_root, "late.local")

	def forbid_recursive_delete(candidate):
		_assert_contained(test_root, candidate)
		raise AssertionError("recursive delete reached with a live site")

	monkeypatch.setattr(bench.teardown, "backups", add_site_during_teardown)
	monkeypatch.setattr(bench_module.shutil, "rmtree", forbid_recursive_delete)

	with pytest.raises(ValidationError, match="non-empty"):
		bench.drop()

	assert (bench_root / "sites" / "late.local" / "site_config.json").is_file()


def test_drop_rejects_target_identity_replacement_before_delete(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_bench(test_root)
	moved_root = test_root / "original-bench"
	bench = Bench(str(bench_root))

	def replace_target(*_args, **_kwargs):
		_assert_contained(test_root, bench_root)
		bench_root.rename(moved_root)
		_make_bench(test_root)

	def forbid_recursive_delete(candidate):
		_assert_contained(test_root, candidate)
		raise AssertionError("recursive delete reached after identity replacement")

	monkeypatch.setattr(bench.teardown, "backups", replace_target)
	monkeypatch.setattr(bench_module.shutil, "rmtree", forbid_recursive_delete)

	with pytest.raises(PathIdentityError, match="identity changed"):
		bench.drop()

	assert moved_root.is_dir()
	assert bench_root.is_dir()


def test_drop_rechecks_bench_signature_before_delete(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_bench(test_root)
	bench = Bench(str(bench_root))

	def invalidate_bench(*_args, **_kwargs):
		config_pids = bench_root / "config" / "pids"
		config = bench_root / "config"
		_assert_contained(test_root, config_pids)
		config_pids.rmdir()
		_assert_contained(test_root, config)
		config.rmdir()

	def forbid_recursive_delete(candidate):
		_assert_contained(test_root, candidate)
		raise AssertionError("recursive delete reached after Bench signature changed")

	monkeypatch.setattr(bench.teardown, "backups", invalidate_bench)
	monkeypatch.setattr(bench_module.shutil, "rmtree", forbid_recursive_delete)

	with pytest.raises(ValidationError, match="changed before removal"):
		bench.drop()

	assert bench_root.is_dir()


def test_drop_rejects_symlinked_bench_before_any_teardown(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_bench(test_root)
	alias = test_root / "bench-alias"
	_assert_contained(test_root, alias, strict=False)
	alias.symlink_to(bench_root, target_is_directory=True)
	bench = Bench(str(alias))
	calls = []
	monkeypatch.setattr(bench.teardown, "backups", lambda *_args, **_kwargs: calls.append("backups"))
	monkeypatch.setattr(bench.teardown, "dirs", lambda *_args, **_kwargs: calls.append("dirs"))

	with pytest.raises(SymlinkPathError):
		bench.drop()

	assert calls == []
	assert alias.is_symlink()
	assert bench_root.is_dir()


def test_drop_passes_only_the_revalidated_canonical_root_to_remove_tree(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	container = test_root / "container"
	container.mkdir()
	bench_root = _make_bench(container)
	external_cwd = test_root / "external"
	external_cwd.mkdir()
	monkeypatch.chdir(external_cwd)
	argument = os.path.join(
		os.path.relpath(container, external_cwd), "unused", "..", bench_root.name
	)
	bench = Bench(argument)
	removed = []

	def record_remove(validated):
		validated.revalidate()
		removed.append(validated.path)

	monkeypatch.setattr(bench.teardown, "backups", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(SafePath, "remove_tree", record_remove)
	monkeypatch.setattr(
		bench_module.shutil,
		"rmtree",
		lambda candidate: (_ for _ in ()).throw(
			AssertionError(f"raw recursive delete reached: {candidate}")
		),
	)

	bench.drop()

	assert bench.name == argument
	assert removed == [bench_root.resolve(strict=True)]
