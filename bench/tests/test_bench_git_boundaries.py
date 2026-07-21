from types import SimpleNamespace
import subprocess

import bench.bench as bench_module
from bench.bench import BenchApps


def test_update_apps_states_keeps_git_ref_in_one_argv_element(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = test_root / "bench"
	app_path = bench_root / "apps" / "demo"
	frappe_path = bench_root / "apps" / "frappe"
	sites_path = bench_root / "sites"
	for name, path in (("demo", app_path), ("frappe", frappe_path)):
		package_path = path / name
		package_path.mkdir(parents=True)
		for marker in ("hooks.py", "modules.txt", "patches.txt"):
			(package_path / marker).write_text("", encoding="utf-8")
	sites_path.mkdir()
	(sites_path / "apps.json").write_text("{}", encoding="utf-8")
	assert app_path.resolve(strict=True).is_relative_to(test_root)

	apps = BenchApps(SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(sites_path / "apps.txt"),
	))

	monkeypatch.setattr(bench_module, "is_git_repo", lambda _path: True)
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0.0"
	)

	calls = []
	outputs = iter(["topic/ref-marker\n", "0123456789abcdef\n"])

	def fake_run_checked(argv, **kwargs):
		calls.append((argv, kwargs))
		return SimpleNamespace(stdout=next(outputs))

	monkeypatch.setattr(bench_module, "run_checked", fake_run_checked, raising=False)

	def forbid_legacy_shell(*_args, **_kwargs):
		raise AssertionError("legacy shell Git boundary was used")

	monkeypatch.setattr(subprocess, "check_output", forbid_legacy_shell)

	apps.update_apps_states(app_name="demo")

	assert calls == [
		(
			["git", "rev-parse", "--abbrev-ref", "HEAD"],
			{"capture_output": True, "cwd": str(app_path)},
		),
		(
			["git", "rev-parse", "topic/ref-marker"],
			{"capture_output": True, "cwd": str(app_path)},
		),
	]
	assert apps.states["demo"]["resolution"] == {
		"branch": "topic/ref-marker",
		"commit_hash": "0123456789abcdef",
	}
