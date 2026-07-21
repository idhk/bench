from types import SimpleNamespace

import pytest

import bench.app as app_module
import bench.utils.app as app_utils


def test_get_upstream_version_passes_branch_and_app_as_argv(monkeypatch):
	calls = []
	outputs = iter(["", "__version__ = '16.0.0'\n"])

	def fake_run_checked(argv, **kwargs):
		calls.append((argv, kwargs))
		return SimpleNamespace(stdout=next(outputs))

	monkeypatch.setattr(app_utils, "run_checked", fake_run_checked, raising=False)

	assert (
		app_utils.get_upstream_version(
			"demo-app", branch="--option-shaped-ref", bench_path="/tmp/bench"
		)
		== "16.0.0"
	)
	assert calls == [
		(
			[
				"git",
				"fetch",
				"--depth=1",
				"--no-tags",
				"--",
				"upstream",
				"--option-shaped-ref",
			],
			{"cwd": "/tmp/bench/apps/demo-app"},
		),
		(
			[
				"git",
				"show",
				"--end-of-options",
				"upstream/--option-shaped-ref:demo-app/__init__.py",
			],
			{
				"capture_output": True,
				"merge_stderr": True,
				"cwd": "/tmp/bench/apps/demo-app",
			},
		),
	]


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
