import json
import logging
import os
import subprocess
from types import SimpleNamespace

import pytest

import bench.app as app_module
import bench.utils.app as app_utils
from bench.app import App
from bench.bench import Bench
from bench.exceptions import CommandFailedError, InvalidRemoteException
from bench.utils.process import ProcessExecutionError


def _make_bench(root):
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)
	(root / "sites" / "common_site_config.json").write_text(
		'{"release_bench": true}', encoding="utf-8"
	)
	return root


def _bound_soft_link_app(bench, source):
	app = object.__new__(App.__wrapped__)
	app.bench = bench
	app.soft_link = True
	app.name = os.path.relpath(source)
	app.mount_path = str(source.resolve())
	app.repo = app.app_name = source.name
	app.tag = None
	return app


def test_get_upstream_version_supports_legacy_git_and_keeps_ref_literal(
	tmp_path, monkeypatch
):
	bench_root = tmp_path / "bench with spaces"
	repo_dir = bench_root / "apps" / "demo-app"
	print(f"temporary test root: {tmp_path.resolve()}")
	assert repo_dir.resolve(strict=False).is_relative_to(tmp_path.resolve())
	calls = []
	outputs = iter(
		["topic;literal\n", "", "__version__ = '16.0.0'\n"]
	)

	def legacy_sink(*_args, **_kwargs):
		pytest.fail("legacy process sink used")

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

	monkeypatch.setattr(app_utils, "run_checked", fake_run_checked, raising=False)
	monkeypatch.setattr(Bench.__wrapped__, "run", legacy_sink)
	monkeypatch.setattr(app_utils.subprocess, "run", legacy_sink)
	monkeypatch.setattr(app_utils.subprocess, "call", legacy_sink)
	monkeypatch.setattr(app_utils.subprocess, "check_output", legacy_sink)

	assert (
		app_utils.get_upstream_version(
			"demo-app",
			branch="topic;literal",
			bench_path=str(bench_root),
		)
		== "16.0.0"
	)
	assert calls == [
		(
			[
				"git",
				"check-ref-format",
				"--branch",
				"topic;literal",
			],
			{"capture_output": True, "cwd": str(repo_dir)},
		),
		(
			[
				"git",
				"fetch",
				"--depth=1",
				"--no-tags",
				"--",
				"upstream",
				"topic;literal",
			],
			{"cwd": str(repo_dir)},
		),
		(
			[
				"git",
				"show",
				"refs/remotes/upstream/topic;literal:demo-app/__init__.py",
			],
			{
				"capture_output": True,
				"merge_stderr": True,
				"cwd": str(repo_dir),
			},
		),
	]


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
def test_get_upstream_version_rejects_untrusted_ref_before_fetch_or_show(
	tmp_path, monkeypatch, branch
):
	bench_root = tmp_path / "bench"
	repo_dir = bench_root / "apps" / "demo-app"
	repo_dir.mkdir(parents=True)
	real_run_checked = app_utils.run_checked
	calls = []

	def validate_only(argv, **kwargs):
		calls.append((argv, kwargs))
		if argv[:3] != ["git", "check-ref-format", "--branch"]:
			pytest.fail("invalid ref reached fetch/show")
		return real_run_checked(argv, **kwargs)

	monkeypatch.setattr(app_utils, "run_checked", validate_only)

	with pytest.raises(
		InvalidRemoteException,
		match="^Failed to fetch from remote named upstream for demo-app$",
	) as error:
		app_utils.get_upstream_version(
			"demo-app",
			branch=branch,
			bench_path=str(bench_root),
		)

	assert branch not in str(error.value)
	assert calls == [
		(
			["git", "check-ref-format", "--branch", branch],
			{"capture_output": True, "cwd": str(repo_dir)},
		)
	]


@pytest.mark.parametrize(
	("branch", "validate_branch"),
	[("topic;literal", True), ("HEAD", False)],
)
def test_get_upstream_version_reads_safe_remote_ref_in_real_repository(
	tmp_path, monkeypatch, branch, validate_branch
):
	source = tmp_path / "upstream source"
	package = source / "demo-app"
	package.mkdir(parents=True)
	(package / "__init__.py").write_text(
		"__version__ = '16.0.0'\n", encoding="utf-8"
	)
	for argv in (
		["git", "init"],
		["git", "config", "user.email", "app-git-boundary@example.invalid"],
		["git", "config", "user.name", "App Git Boundary Test"],
		["git", "config", "commit.gpgsign", "false"],
		["git", "add", "."],
		["git", "commit", "-m", "test fixture"],
		["git", "branch", "-M", "topic;literal"],
	):
		subprocess.run(
			argv,
			cwd=source,
			capture_output=True,
			check=True,
			text=True,
		)

	bench_root = tmp_path / "bench with spaces"
	repo_dir = bench_root / "apps" / "demo-app"
	repo_dir.parent.mkdir(parents=True)
	subprocess.run(
		["git", "clone", str(source), str(repo_dir)],
		capture_output=True,
		check=True,
		text=True,
	)
	subprocess.run(
		["git", "remote", "rename", "origin", "upstream"],
		cwd=repo_dir,
		capture_output=True,
		check=True,
		text=True,
	)
	real_run_checked = app_utils.run_checked
	calls = []

	def record_and_run(argv, **kwargs):
		calls.append((argv, kwargs))
		return real_run_checked(argv, **kwargs)

	monkeypatch.setattr(app_utils, "run_checked", record_and_run)

	assert (
		app_utils.get_upstream_version(
			"demo-app",
			branch=branch,
			bench_path=str(bench_root),
		)
		== "16.0.0"
	)
	expected_calls = []
	if validate_branch:
		expected_calls.append(
			(
				["git", "check-ref-format", "--branch", branch],
				{"capture_output": True, "cwd": str(repo_dir)},
			)
		)
	expected_calls.extend(
		[
			(
				[
					"git",
					"fetch",
					"--depth=1",
					"--no-tags",
					"--",
					"upstream",
					branch,
				],
				{"cwd": str(repo_dir)},
			),
			(
				[
					"git",
					"show",
					f"refs/remotes/upstream/{branch}:demo-app/__init__.py",
				],
				{
					"capture_output": True,
					"merge_stderr": True,
					"cwd": str(repo_dir),
				},
			),
		]
	)
	assert calls == expected_calls


def test_bound_app_get_uses_complete_argv_and_never_bench_run(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench with spaces")
	source = tmp_path / "relative source with spaces"
	source.mkdir()
	bench = Bench.__wrapped__(str(root))
	clone = App.__wrapped__(
		"https://git.example.com/org/demo.git",
		branch="--option-shaped-ref",
		bench=bench,
	)
	soft_link = _bound_soft_link_app(bench, source)
	calls = []
	monkeypatch.setattr(
		bench,
		"run",
		lambda *_args, **_kwargs: pytest.fail("App.get fell back to Bench.run"),
	)
	monkeypatch.setattr(
		app_module,
		"run_checked",
		lambda argv, **kwargs: calls.append((argv, kwargs))
		or SimpleNamespace(stdout="", stderr=""),
	)
	monkeypatch.chdir(tmp_path)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (root / "apps").resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		clone.get(token=token)
		soft_link.get(token=token)

	assert calls[0][0] == [
		"git",
		"clone",
		"--branch",
		"--option-shaped-ref",
		"--origin",
		"upstream",
		"--",
		"https://git.example.com/org/demo.git",
	]
	assert calls[0][1]["cwd"] == root / "apps"
	assert calls[1][0] == ["ln", "-s", "--", str(source.resolve())]
	assert calls[1][1]["cwd"] == root / "apps"


@pytest.mark.parametrize("spelling", ["relative", "absolute", "file-url"])
def test_local_clone_executes_with_construction_time_absolute_source(
	tmp_path, monkeypatch, spelling
):
	root = _make_bench(tmp_path / "bench")
	source = tmp_path / "local source"
	source.mkdir()
	subprocess.run(
		["git", "init", "--quiet"], cwd=source, check=True, capture_output=True
	)
	monkeypatch.chdir(tmp_path)
	name = {
		"relative": source.name,
		"absolute": str(source),
		"file-url": source.as_uri(),
	}[spelling]
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__(name, bench=bench)
	real_run_checked = app_module.run_checked
	calls = []

	def record_and_run(argv, **kwargs):
		calls.append((argv, kwargs))
		return real_run_checked(argv, **kwargs)

	monkeypatch.setattr(app_module, "run_checked", record_and_run)
	decoy = tmp_path / "decoy cwd"
	decoy.mkdir()
	monkeypatch.chdir(decoy)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert source.resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app.get(token=token)

	assert calls[0][0] == [
		"git",
		"clone",
		"--origin",
		"upstream",
		"--",
		str(source.resolve()),
	]
	assert calls[0][1]["cwd"] == root / "apps"
	assert (root / "apps" / source.name / ".git").is_dir()


@pytest.mark.parametrize(
	("target_config", "decoy_config", "expected_shallow"),
	[
		(
			{"release_bench": False, "shallow_clone": True},
			{"release_bench": True, "shallow_clone": False},
			True,
		),
		(
			{"release_bench": True, "shallow_clone": False},
			{"release_bench": False, "shallow_clone": True},
			False,
		),
	],
)
def test_clone_shallow_policy_comes_from_leased_bench_after_chdir(
	tmp_path, monkeypatch, target_config, decoy_config, expected_shallow
):
	target = _make_bench(tmp_path / "target")
	decoy = _make_bench(tmp_path / "decoy")
	(target / "sites" / "common_site_config.json").write_text(
		json.dumps(target_config), encoding="utf-8"
	)
	(decoy / "sites" / "common_site_config.json").write_text(
		json.dumps(decoy_config), encoding="utf-8"
	)
	monkeypatch.chdir(target)
	bench = Bench.__wrapped__(".")
	app = App.__wrapped__(
		"https://git.example.com/org/demo.git",
		bench=bench,
	)
	calls = []
	monkeypatch.setattr(
		app_module,
		"run_checked",
		lambda argv, **kwargs: calls.append((argv, kwargs))
		or SimpleNamespace(stdout="", stderr=""),
	)
	monkeypatch.chdir(decoy)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert target.resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app.get(token=token)

	expected = ["git", "clone"]
	if expected_shallow:
		expected.extend(["--depth", "1"])
	expected.extend(
		[
			"--origin",
			"upstream",
			"--",
			"https://git.example.com/org/demo.git",
		]
	)
	assert calls == [
		(
			expected,
			{
				"cwd": target / "apps",
				"env": app_module._git_env_without_tracing(),
				"capture_output": True,
				"display": True,
			},
		)
	]


@pytest.mark.parametrize("exit_code", [0, 19])
def test_git_clone_child_output_and_trace_environment_are_suppressed(
	tmp_path, monkeypatch, capsys, caplog, exit_code
):
	secret = "git-child-secret-marker"
	root = _make_bench(tmp_path / "bench")
	fake_bin = tmp_path / "fake-bin"
	fake_bin.mkdir()
	fake_git = fake_bin / "git"
	fake_git.write_text(
		"#!/bin/sh\n"
		'printf "%s" "$FAKE_GIT_EXIT" > "$FAKE_GIT_STARTED"\n'
		'printf "%s\\n" "$*"\n'
		'printf "%s %s\\n" "$GIT_TRACE2_EVENT" "$*" >&2\n'
		'exit "$FAKE_GIT_EXIT"\n',
		encoding="utf-8",
	)
	fake_git.chmod(0o755)
	monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
	monkeypatch.setenv("FAKE_GIT_EXIT", str(exit_code))
	started = tmp_path / f"fake-git-started-{exit_code}"
	monkeypatch.setenv("FAKE_GIT_STARTED", str(started))
	monkeypatch.setenv("GIT_TRACE", "1")
	monkeypatch.setenv("GIT_TRACE_CURL", "1")
	monkeypatch.setenv("GIT_CURL_VERBOSE", "1")
	monkeypatch.setenv("GIT_TRACE2_EVENT", secret)
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__(
		f"https://oauth-user:{secret}@git.example.com/org/demo.git",
		bench=bench,
	)
	caplog.set_level(logging.DEBUG, logger=app_module.logger.name)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (root / "apps").resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		if exit_code:
			with pytest.raises(CommandFailedError, match="exit status 19") as error:
				app.get(token=token)
			assert secret not in str(error.value)
		else:
			app.get(token=token)

	captured = capsys.readouterr()
	rendered = captured.out + captured.err + caplog.text
	assert started.read_text(encoding="utf-8") == str(exit_code)
	assert secret not in rendered


@pytest.mark.parametrize("from_state", [True, False])
def test_install_resolved_deps_uses_argv_for_git_metadata(
	tmp_path, monkeypatch, from_state
):
	app_path = tmp_path / "bench with spaces" / "apps" / "demo"
	app_path.mkdir(parents=True)
	states = (
		{"demo": {"resolution": {"branch": "--option-shaped-ref"}}}
		if from_state
		else {}
	)
	token = object()
	bench = SimpleNamespace(
		apps=SimpleNamespace(
			states=states,
			validate_mutation_token=lambda **kwargs: kwargs["token"] is token,
		)
	)

	def legacy_sink(*_args, **_kwargs):
		pytest.fail("legacy string process sink used")

	bench.run = legacy_sink
	monkeypatch.setattr(Bench.__wrapped__, "run", legacy_sink)
	monkeypatch.setattr(app_module.subprocess, "check_output", legacy_sink)
	resolved_app = SimpleNamespace(
		tag=None,
		name="demo",
		update_app_state=lambda **_kwargs: None,
		install_resolved_apps=lambda **_kwargs: None,
	)

	monkeypatch.setattr(
		app_utils,
		"check_existing_dir",
		lambda _bench_path, _repo_name: (True, str(app_path)),
	)
	monkeypatch.setattr(app_module.click, "confirm", lambda _message: False)

	calls = []
	outputs = iter(
		(["--option-shaped-ref\n"] if not from_state else [])
		+ ["upstream\n", "refs/remotes/upstream/main\n"]
	)

	def fake_run_checked(argv, **kwargs):
		calls.append((argv, kwargs))
		return SimpleNamespace(stdout=next(outputs))

	monkeypatch.setattr(app_module, "run_checked", fake_run_checked, raising=False)

	app_module.install_resolved_deps(
		bench,
		{"demo": resolved_app},
		bench_path=str(tmp_path / "bench with spaces"),
		token=token,
	)

	expected = []
	if not from_state:
		expected.append(
			(
				["git", "rev-parse", "--abbrev-ref", "HEAD"],
				{"capture_output": True, "cwd": str(app_path)},
			)
		)
	expected.extend(
		[
			(
				["git", "config", "--get", "branch.--option-shaped-ref.remote"],
				{"capture_output": True, "cwd": str(app_path)},
			),
			(
				[
					"git",
					"symbolic-ref",
					"--",
					"refs/remotes/upstream/HEAD",
				],
				{"capture_output": True, "cwd": str(app_path)},
			),
		]
	)
	assert calls == expected
