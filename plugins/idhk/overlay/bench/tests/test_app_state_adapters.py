import json
import logging
from types import SimpleNamespace

import pytest

import bench.app as app_module
import bench.bench as bench_module
from bench.app import App
from bench.bench import Bench
from bench.exceptions import AppInstallationError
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


def _make_frappe_app(root, name):
	package = root / "apps" / name / name
	package.mkdir(parents=True)
	for marker in ("hooks.py", "modules.txt", "patches.txt"):
		(package / marker).write_text("", encoding="utf-8")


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


def test_update_app_state_publishes_canonical_name_without_authenticated_url(
	tmp_path, monkeypatch
):
	secret = "manifest-secret-marker"
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__(
		f"https://oauth-user:{secret}@git.example.com/org/demo.git",
		bench=bench,
	)
	monkeypatch.setattr(bench_module, "get_current_version", lambda *_args: "1.0")
	monkeypatch.setattr(bench_module, "is_git_repo", lambda _path: False)

	with bench.apps.mutation() as token:
		app.update_app_state(token=token)

	apps_payload = (root / "sites" / "apps.txt").read_text(encoding="utf-8")
	states_payload = (root / "sites" / "apps.json").read_text(encoding="utf-8")
	assert apps_payload.splitlines() == ["frappe", "demo"]
	assert list(json.loads(states_payload)) == ["frappe", "demo"]
	assert secret not in apps_payload
	assert secret not in states_payload
	assert "https://" not in apps_payload


def test_authenticated_url_is_not_rendered_or_used_as_package_label(
	tmp_path, monkeypatch, capsys, caplog
):
	secret = "output-secret-marker"
	root = _bench_root(tmp_path)
	app_dir = root / "apps" / "demo"
	app_dir.mkdir()
	(app_dir / "pyproject.toml").write_text(
		'[project]\nname = "demo"\n', encoding="utf-8"
	)
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__(
		f"https://oauth-user:{secret}@git.example.com/org/demo.git",
		bench=bench,
	)
	process_calls = []
	monkeypatch.setattr(app_module, "install_app", lambda **_kwargs: None)
	monkeypatch.setattr(
		bench, "run", lambda command, **_kwargs: process_calls.append(command)
	)
	caplog.set_level(logging.DEBUG, logger=app_module.logger.name)

	with bench.apps.mutation() as token:
		app.install(token=token, restart_bench=False)
		app.uninstall(token=token)

	captured = capsys.readouterr()
	rendered = captured.out + captured.err + caplog.text
	assert secret not in rendered
	assert all(secret not in command for command in process_calls)
	assert "demo" in rendered


def test_app_adapter_rejects_token_from_another_repository_same_path(tmp_path):
	root = _bench_root(tmp_path)
	owner = Bench.__wrapped__(str(root))
	other_repository = Bench.__wrapped__(str(root))
	app = _app_bound_to(other_repository)

	with owner.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="active lease"):
			app.update_app_state(token=token)


@pytest.mark.parametrize("using_uv", [False, True])
def test_uninstall_uses_leased_bench_python_and_cwd_after_chdir(
	tmp_path, monkeypatch, using_uv
):
	target = _bench_root(tmp_path / "target")
	decoy = _bench_root(tmp_path / "decoy")
	monkeypatch.chdir(target)
	bench = Bench.__wrapped__(".")
	app = _app_bound_to(bench)
	monkeypatch.chdir(decoy)
	calls = []
	monkeypatch.setattr(app_module, "use_uv", lambda: using_uv)
	monkeypatch.setattr(
		bench,
		"run",
		lambda command, **kwargs: calls.append((command, kwargs)),
	)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (target / "env").resolve(strict=False).is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app.uninstall(token=token)

	python = str(target / "env" / "bin" / "python")
	expected = (
		f"uv pip uninstall demo --python {python}"
		if using_uv
		else f"{python} -m pip uninstall -y demo"
	)
	assert calls == [(expected, {"cwd": str(target)})]
	assert str(decoy / "env") not in calls[0][0]


def test_relative_bound_bench_uses_original_root_after_chdir(tmp_path, monkeypatch):
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	root = _bench_root(workspace)
	decoy_parent = workspace / "other cwd"
	decoy_parent.mkdir()
	decoy = _bench_root(decoy_parent)
	for bench_root, version in ((root, "target"), (decoy, "decoy")):
		app_dir = bench_root / "apps" / "demo"
		app_dir.mkdir()
		(app_dir / "pyproject.toml").write_text(
			f'[project]\nname = "demo"\nversion = "{version}"\n',
			encoding="utf-8",
		)

	monkeypatch.chdir(workspace)
	bench = Bench.__wrapped__("bench with spaces")
	app = App.__wrapped__(
		"https://git.example.com/org/demo.git",
		bench=bench,
	)
	process_calls = []
	monkeypatch.setattr(
		app_module,
		"run_checked",
		lambda argv, **kwargs: process_calls.append((argv, kwargs))
		or SimpleNamespace(stdout="", stderr=""),
	)
	monkeypatch.chdir(decoy_parent)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (root / "apps" / "demo").resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app.get(token=token)

	assert process_calls[0][1]["cwd"] == root / "apps"
	assert app.get_pyproject()["project"]["version"] == "target"


def test_install_app_anchors_every_side_effect_to_bound_root_after_chdir(
	tmp_path, monkeypatch
):
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	root = _bench_root(workspace)
	decoy_parent = workspace / "other cwd"
	decoy_parent.mkdir()
	decoy = _bench_root(decoy_parent)
	for bench_root, developer_mode in ((root, False), (decoy, True)):
		(bench_root / "apps" / "demo").mkdir()
		(bench_root / "sites" / "common_site_config.json").write_text(
			json.dumps({"developer_mode": developer_mode}), encoding="utf-8"
		)

	monkeypatch.chdir(workspace)
	bench = Bench.__wrapped__("bench with spaces")
	monkeypatch.chdir(decoy_parent)
	process_calls = []
	sync_calls = []
	build_calls = []
	dev_calls = []
	monkeypatch.setattr(app_module, "use_uv", lambda: False)
	monkeypatch.setattr(app_module.logger, "log", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(
		bench,
		"run",
		lambda command, **kwargs: process_calls.append((command, kwargs)),
	)
	monkeypatch.setattr(
		bench.apps, "sync", lambda **kwargs: sync_calls.append(kwargs)
	)
	monkeypatch.setattr(
		app_module,
		"build_assets",
		lambda **kwargs: build_calls.append(kwargs),
	)
	monkeypatch.setattr(
		app_module,
		"install_python_dev_dependencies",
		lambda **kwargs: dev_calls.append(kwargs),
	)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (root / "apps" / "demo").resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app_module.install_app(
			"demo",
			bench_path=bench.name,
			bench=bench,
			token=token,
			restart_bench=False,
		)

	assert str(root / "env" / "bin" / "python") in process_calls[0][0]
	assert str(decoy) not in process_calls[0][0]
	assert sync_calls[0]["app_dir"] == str(root / "apps" / "demo")
	assert build_calls == [
		{"bench_path": str(root), "app": "demo", "using_cached": False}
	]
	assert dev_calls == []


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


def test_install_app_failure_uses_safe_exception_diagnostic(
	tmp_path, monkeypatch, capsys
):
	secret = "install-error-secret-marker"
	root = _bench_root(tmp_path)
	(root / "apps" / "demo").mkdir()
	bench = Bench.__wrapped__(str(root))
	monkeypatch.setattr(app_module, "use_uv", lambda: False)
	monkeypatch.setattr(app_module.logger, "info", lambda *_args, **_kwargs: None)
	monkeypatch.setattr(
		bench,
		"run",
		lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError(secret)),
	)

	with bench.apps.mutation() as token:
		with pytest.raises(SystemExit) as error:
			app_module.install_app(
				"demo",
				bench_path=str(root),
				bench=bench,
				token=token,
				skip_assets=True,
				restart_bench=False,
			)

	assert error.value.code == 167
	captured = capsys.readouterr()
	assert secret not in captured.out + captured.err
	assert "RuntimeError" in captured.err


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


@pytest.mark.parametrize("manifest", ["pyproject", "setup-py"])
@pytest.mark.parametrize(
	"declared_name",
	[
		"bad name",
		"bad\nname",
		"bad\x01name",
		"--option=secret-option-marker",
		"user:secret-credential-marker@example.com",
		"trailing-",
		".leading",
		"éclair",
	],
)
def test_install_rejects_invalid_manifest_name_before_side_effects(
	tmp_path, monkeypatch, capsys, caplog, manifest, declared_name
):
	root = _bench_root(tmp_path)
	source = root / "apps" / "folder"
	source.mkdir()
	if manifest == "pyproject":
		(source / "pyproject.toml").write_text(
			f"[project]\nname = {json.dumps(declared_name)}\n",
			encoding="utf-8",
		)
	else:
		(source / "setup.py").write_text(
			f"from setuptools import setup\nsetup(name={declared_name!r})\n",
			encoding="utf-8",
		)
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__("folder", bench=bench)
	app.tag = None
	install_calls = []
	monkeypatch.setattr(
		app_module,
		"install_app",
		lambda **kwargs: install_calls.append(kwargs),
	)
	caplog.set_level(logging.DEBUG, logger=app_module.logger.name)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert source.resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		with pytest.raises(
			AppInstallationError, match="App package name is invalid"
		) as error:
			app.install(token=token, restart_bench=False)

	captured = capsys.readouterr()
	rendered = captured.out + captured.err + caplog.text
	assert declared_name not in str(error.value)
	assert declared_name not in rendered
	assert "secret-option-marker" not in rendered
	assert "secret-credential-marker" not in rendered
	assert source.is_dir()
	assert sorted(path.name for path in (root / "apps").iterdir()) == ["folder"]
	assert install_calls == []
	assert not (root / "sites" / "apps.txt").exists()
	assert not (root / "sites" / "apps.json").exists()


@pytest.mark.parametrize("manifest", ["pyproject", "setup-py"])
def test_install_accepts_supported_manifest_name(tmp_path, monkeypatch, manifest):
	root = _bench_root(tmp_path)
	source = root / "apps" / "folder"
	source.mkdir()
	declared_name = "Demo.app_name-2"
	if manifest == "pyproject":
		(source / "pyproject.toml").write_text(
			f"[project]\nname = {json.dumps(declared_name)}\n",
			encoding="utf-8",
		)
	else:
		(source / "setup.py").write_text(
			f"from setuptools import setup\nsetup(name={declared_name!r})\n",
			encoding="utf-8",
		)
	bench = Bench.__wrapped__(str(root))
	app = App.__wrapped__("folder", bench=bench)
	app.tag = None
	install_calls = []
	monkeypatch.setattr(
		app_module,
		"install_app",
		lambda **kwargs: install_calls.append(kwargs),
	)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert source.resolve().is_relative_to(tmp_path.resolve())

	with bench.apps.mutation() as token:
		app.install(token=token, restart_bench=False)

	assert not source.exists()
	assert (root / "apps" / declared_name).is_dir()
	assert [call["app"] for call in install_calls] == [declared_name]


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
