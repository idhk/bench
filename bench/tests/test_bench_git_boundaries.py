from types import SimpleNamespace
import subprocess

import pytest

import bench.bench as bench_module
from bench.bench import BenchApps
from bench.utils.process import ProcessExecutionError
from bench.utils.state import AppsStateInvariantError


def _make_real_git_bench(test_root):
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

	commands = [
		["git", "init"],
		["git", "config", "user.email", "bench-git-boundary@example.invalid"],
		["git", "config", "user.name", "Bench Git Boundary Test"],
		["git", "config", "commit.gpgsign", "false"],
		["git", "add", "."],
		["git", "commit", "-m", "test fixture"],
	]
	for argv in commands:
		subprocess.run(argv, cwd=app_path, capture_output=True, check=True, text=True)
	commit_id = subprocess.run(
		["git", "rev-parse", "HEAD"],
		cwd=app_path,
		capture_output=True,
		check=True,
		text=True,
	).stdout.strip()
	return bench_root, app_path, sites_path, commit_id


@pytest.mark.parametrize(
	"commit_id",
	[
		"0123456789abcdef0123456789abcdef01234567",
		"a" * 64,
	],
)
def test_update_apps_states_supports_legacy_git_and_keeps_ref_literal(
	tmp_path, monkeypatch, commit_id
):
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
	outputs = iter(["topic/ref-marker\n", "topic/ref-marker\n", f"{commit_id}\n"])

	def fake_run_checked(argv, **kwargs):
		calls.append((argv, kwargs))
		if "--end-of-options" in argv:
			result = subprocess.CompletedProcess(
				argv,
				129,
				stdout="",
				stderr="error: unknown option `end-of-options'",
			)
			raise ProcessExecutionError(result, argv)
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
			[
				"git",
				"check-ref-format",
				"--branch",
				"topic/ref-marker",
			],
			{"capture_output": True, "cwd": str(app_path)},
		),
		(
			[
				"git",
				"rev-parse",
				"--verify",
				"topic/ref-marker^{commit}",
			],
			{"capture_output": True, "cwd": str(app_path)},
		),
	]
	assert apps.states["demo"]["resolution"] == {
		"branch": "topic/ref-marker",
		"commit_hash": commit_id,
	}


@pytest.mark.parametrize(
	"git_output",
	[
		"",
		"\n",
		f"{'a' * 39}\n",
		f"{'a' * 41}\n",
		f"{'g' * 40}\n",
		f"{'a' * 40}\n{'b' * 40}\n",
		f"{'a' * 40}\n\n",
	],
)
def test_update_apps_states_rejects_ambiguous_or_invalid_commit_output(
	tmp_path, monkeypatch, git_output
):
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
	states_path = sites_path / "apps.json"
	states_path.write_text("{}", encoding="utf-8")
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
	def fake_run_checked(argv, **_kwargs):
		if argv[:3] == ["git", "check-ref-format", "--branch"]:
			return SimpleNamespace(stdout="topic/ref\n")
		return SimpleNamespace(stdout=git_output)

	monkeypatch.setattr(bench_module, "run_checked", fake_run_checked)

	with pytest.raises(AppsStateInvariantError, match="object id"):
		apps.update_apps_states(app_name="demo", branch="topic/ref")

	assert states_path.read_text(encoding="utf-8") == "{}"
	assert not (sites_path / "apps.txt").exists()
	assert not (sites_path / ".apps-state.pending.json").exists()


def test_update_apps_states_resolves_commit_in_a_real_git_repository(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root, _app_path, sites_path, expected_commit = _make_real_git_bench(
		test_root
	)
	apps = BenchApps(SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(sites_path / "apps.txt"),
	))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0.0"
	)

	apps.update_apps_states(app_name="demo", branch="HEAD")

	assert apps.states["demo"]["resolution"] == {
		"branch": "HEAD",
		"commit_hash": expected_commit,
	}


def test_shell_metacharacter_git_ref_is_resolved_literally(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root, app_path, sites_path, expected_commit = _make_real_git_bench(
		test_root
	)
	subprocess.run(
		["git", "branch", "topic;literal"],
		cwd=app_path,
		capture_output=True,
		check=True,
		text=True,
	)
	apps = BenchApps(SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(sites_path / "apps.txt"),
	))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0.0"
	)

	apps.update_apps_states(app_name="demo", branch="topic;literal")

	assert apps.states["demo"]["resolution"] == {
		"branch": "topic;literal",
		"commit_hash": expected_commit,
	}


@pytest.mark.parametrize(
	"branch",
	["release-v1", "refs/tags/release-v1", "upstream/topic/ref"],
)
def test_named_git_ref_forms_keep_existing_resolution_semantics(
	tmp_path, monkeypatch, branch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root, app_path, sites_path, expected_commit = _make_real_git_bench(
		test_root
	)
	for argv in (
		["git", "tag", "release-v1"],
		[
			"git",
			"update-ref",
			"refs/remotes/upstream/topic/ref",
			"HEAD",
		],
	):
		subprocess.run(
			argv,
			cwd=app_path,
			capture_output=True,
			check=True,
			text=True,
		)
	apps = BenchApps(SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(sites_path / "apps.txt"),
	))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0.0"
	)

	apps.update_apps_states(app_name="demo", branch=branch)

	assert apps.states["demo"]["resolution"] == {
		"branch": branch,
		"commit_hash": expected_commit,
	}


@pytest.mark.parametrize(
	"branch",
	[
		"--all",
		"topic\nnext",
		"HEAD^{tree}",
		"topic:refs/heads/owned",
		"topic..other",
		"topic*glob",
	],
)
def test_untrusted_git_ref_fails_without_publishing_state(
	tmp_path, monkeypatch, branch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root, _app_path, sites_path, _commit_id = _make_real_git_bench(test_root)
	states_path = sites_path / "apps.json"
	apps = BenchApps(SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(sites_path / "apps.txt"),
	))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0.0"
	)
	real_run_checked = bench_module.run_checked
	calls = []

	def record_run_checked(argv, **kwargs):
		calls.append((argv, kwargs))
		return real_run_checked(argv, **kwargs)

	monkeypatch.setattr(bench_module, "run_checked", record_run_checked)

	with pytest.raises(AppsStateInvariantError, match="^Git branch name is invalid$") as error:
		apps.update_apps_states(app_name="demo", branch=branch)

	assert branch not in str(error.value)
	assert calls == [
		(
			["git", "check-ref-format", "--branch", branch],
			{"capture_output": True, "cwd": str(bench_root / "apps" / "demo")},
		)
	]
	assert states_path.read_text(encoding="utf-8") == "{}"
	assert not (sites_path / "apps.txt").exists()
	assert not (sites_path / ".apps-state.pending.json").exists()
