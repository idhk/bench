from types import SimpleNamespace

import pytest

import bench.app as app_module
from bench.app import App
from bench.bench import Bench
from bench.utils.app import get_app_name
from bench.utils.state import AppsStateTokenError


def _bench_root(tmp_path):
	root = tmp_path / "bench with spaces"
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)
	return root


def _app_bound_to(bench, name="demo"):
	app = object.__new__(App.__wrapped__)
	app.bench = bench
	app.app_name = name
	app.name = name
	app.tag = "develop"
	app.local_resolution = []
	return app


def test_update_app_state_reuses_bound_bench_repository_and_token(
	tmp_path, monkeypatch
):
	bench = Bench.__wrapped__(str(_bench_root(tmp_path)))
	app = _app_bound_to(bench)
	calls = []
	monkeypatch.setattr(
		bench.apps,
		"sync",
		lambda **kwargs: calls.append(kwargs),
	)

	with bench.apps.mutation() as token:
		app.update_app_state(token=token)

	assert calls == [
		{
			"app_dir": "demo",
			"app_name": "demo",
			"branch": "develop",
			"required": [],
			"token": token,
		}
	]


def test_app_adapter_rejects_token_from_another_repository_same_path(tmp_path):
	root = _bench_root(tmp_path)
	owner = Bench.__wrapped__(str(root))
	other_repository = Bench.__wrapped__(str(root))
	app = _app_bound_to(other_repository)

	with owner.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="active lease"):
			app.update_app_state(token=token)


def test_install_app_borrowed_token_uses_exact_bench_instance(tmp_path, monkeypatch):
	root = _bench_root(tmp_path)
	bench = Bench.__wrapped__(str(root))
	process_calls = []
	sync_calls = []
	monkeypatch.setattr(app_module, "use_uv", lambda: False)
	monkeypatch.setattr(app_module.logger, "log", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(
		bench,
		"run",
		lambda command, **kwargs: process_calls.append((command, kwargs)),
	)
	monkeypatch.setattr(
		bench.apps,
		"sync",
		lambda **kwargs: sync_calls.append(kwargs),
	)

	with bench.apps.mutation() as token:
		app_module.install_app(
			"demo",
			bench_path=str(root),
			bench=bench,
			token=token,
			skip_assets=True,
			restart_bench=False,
		)

	assert len(process_calls) == 1
	assert sync_calls == [
		{
			"app_name": "demo",
			"required": [],
			"branch": None,
			"app_dir": str(root / "apps" / "demo"),
			"token": token,
		}
	]


def test_install_app_revalidates_lease_after_reload(tmp_path, monkeypatch):
	root = _bench_root(tmp_path)
	bench = Bench.__wrapped__(str(root))
	monkeypatch.setattr(app_module, "use_uv", lambda: False)
	monkeypatch.setattr(app_module.logger, "log", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(bench, "run", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(bench.apps, "sync", lambda **_kwargs: None)

	def replace_sites(*_args, **_kwargs):
		(root / "sites").rename(root / "replaced-sites")
		(root / "sites").mkdir()

	monkeypatch.setattr(bench, "reload", replace_sites)

	with bench.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="filesystem identity changed"):
			app_module.install_app(
				"demo",
				bench_path=str(root),
				bench=bench,
				token=token,
				skip_assets=True,
			)


def test_install_app_rejects_borrowed_token_without_exact_bench(tmp_path):
	root = _bench_root(tmp_path)
	owner = Bench.__wrapped__(str(root))

	with owner.apps.mutation() as token:
		with pytest.raises(TypeError, match="bench is required"):
			app_module.install_app(
				"demo",
				bench_path=str(root),
				token=token,
				skip_assets=True,
				restart_bench=False,
			)


def test_install_resolved_deps_passes_one_token_to_nested_apps(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	bench = Bench.__wrapped__(str(root))
	child = SimpleNamespace(
		install_resolved_apps_calls=[],
		install_resolved_apps=lambda **kwargs: child.install_resolved_apps_calls.append(
			kwargs
		),
	)
	monkeypatch.setattr(
		"bench.utils.app.check_existing_dir",
		lambda _bench_path, _repo_name: (False, str(root / "apps" / "child")),
	)

	with bench.apps.mutation() as token:
		app_module.install_resolved_deps(
			bench,
			{"child": child},
			bench_path=str(root),
			token=token,
		)

	assert child.install_resolved_apps_calls == [
		{"skip_assets": False, "verbose": False, "token": token}
	]


def test_get_app_name_rename_borrows_the_active_token(tmp_path):
	root = _bench_root(tmp_path)
	source = root / "apps" / "folder_name"
	source.mkdir()
	(source / "pyproject.toml").write_text(
		'[project]\nname = "distribution-name"\n', encoding="utf-8"
	)
	bench = Bench.__wrapped__(str(root))

	with bench.apps.mutation() as token:
		assert (
			get_app_name(
				str(root),
				"folder_name",
				bench_apps=bench.apps,
				token=token,
			)
			== "distribution-name"
		)

	assert not source.exists()
	assert (root / "apps" / "distribution-name").is_dir()


def test_get_app_holds_one_final_bench_token_for_nested_mutations(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	calls = []

	class FakeApp:
		def __init__(self, name, branch=None, bench=None, **_kwargs):
			self.name = name
			self.url = name
			self.repo = "demo"
			self.app_name = "demo"
			self.tag = branch
			self.required_by = None
			self.bench = bench

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("get", token, self.bench))

		def install(self, *, token, **_kwargs):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("install", token, self.bench))

		def set_cache(self, _compress):
			calls.append(("cache", None, self.bench))

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(
		"bench.utils.app.check_existing_dir",
		lambda _bench_path, _repo_name: (False, str(root / "apps" / "demo")),
	)

	app_module.get_app("https://example.invalid/org/demo.git", bench_path=str(root))

	assert [call[0] for call in calls] == ["get", "install", "cache"]
	assert calls[0][1] is calls[1][1]
	assert all(call[2].name == str(root.resolve()) for call in calls)


def test_init_bench_rebinds_app_before_acquiring_final_lease(tmp_path, monkeypatch):
	parent = tmp_path / "parent with spaces"
	parent.mkdir()
	monkeypatch.chdir(parent)
	calls = []

	class FakeApp:
		def __init__(self, name, branch=None, bench=None, **_kwargs):
			self.name = name
			self.url = name
			self.repo = "demo"
			self.app_name = "demo"
			self.tag = branch
			self.required_by = None
			self.bench = bench

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append((token, self.bench.name))

		def install(self, *, token, **_kwargs):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append((token, self.bench.name))

		def set_cache(self, _compress):
			return False

	def fake_init(*, path, **_kwargs):
		for relative in ("apps", "sites", "config", "logs", "config/pids"):
			(app_module.Path(path) / relative).mkdir(parents=True, exist_ok=True)

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr("bench.utils.system.init", fake_init)
	monkeypatch.setattr(
		"bench.utils.app.check_existing_dir",
		lambda bench_path, _repo_name: (False, str(app_module.Path(bench_path) / "apps" / "demo")),
	)

	app_module.get_app(
		"https://example.invalid/org/demo.git",
		bench_path=".",
		init_bench=True,
	)

	expected_root = str((parent / "demo-bench").resolve())
	assert len(calls) == 2
	assert calls[0][0] is calls[1][0]
	assert [call[1] for call in calls] == [expected_root, expected_root]
