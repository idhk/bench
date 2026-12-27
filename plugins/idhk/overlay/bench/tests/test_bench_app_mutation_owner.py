from contextlib import contextmanager
import inspect
import json

import pytest

import bench.app as app_module
import bench.bench as bench_module
from bench.bench import Bench, BenchApps
from bench.exceptions import InvalidRemoteException
from bench.utils.state import AppsStateTokenError


def _bench_root(tmp_path):
	root = tmp_path / "bench"
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)
	return root


def _make_frappe_app(root, name):
	package = root / "apps" / name / name
	package.mkdir(parents=True)
	for marker in ("hooks.py", "modules.txt", "patches.txt"):
		(package / marker).write_text("", encoding="utf-8")


def test_bench_apps_side_effect_adapters_require_keyword_only_tokens():
	for adapter in (BenchApps.add, BenchApps.remove):
		parameter = inspect.signature(adapter).parameters["token"]
		assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
		assert parameter.default is inspect.Parameter.empty


def test_bench_install_owns_one_token_for_add_and_final_sync(tmp_path, monkeypatch):
	bench = Bench.__wrapped__(str(_bench_root(tmp_path)))
	acquired_tokens = []
	calls = []
	real_mutation = bench.apps.mutation

	@contextmanager
	def count_mutation():
		with real_mutation() as token:
			acquired_tokens.append(token)
			yield token

	class FakeApp:
		def __init__(self, name, branch=None, bench=None):
			self.app_name = name
			self.branch = branch
			self.bench = bench
			calls.append(("construct", bench))

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("get", token))

		def install(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("install", token))

	def sync(*, token, **_kwargs):
		bench.apps.validate_mutation_token(token=token)
		calls.append(("sync", token))

	monkeypatch.setattr(bench.apps, "mutation", count_mutation)
	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(bench.apps, "sync", sync)

	bench.install("demo", branch="stable")

	assert len(acquired_tokens) == 1
	token = acquired_tokens[0]
	assert calls == [
		("construct", bench),
		("get", token),
		("install", token),
		("sync", token),
	]
	assert bench.apps.apps == ["demo"]


def test_bench_uninstall_owns_one_token_and_reloads_after_release(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	acquired_tokens = []
	calls = []
	real_mutation = bench.apps.mutation

	@contextmanager
	def count_mutation():
		with real_mutation() as token:
			acquired_tokens.append(token)
			yield token

	class FakeApp:
		def __init__(self, name, bench=None, to_clone=True):
			self.app_name = name
			self.bench = bench
			calls.append(("construct", bench, to_clone))

		def uninstall(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("uninstall", token))

		def remove(self, no_backup=False, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("remove", token, no_backup))

	def sync(*, token, **_kwargs):
		bench.apps.validate_mutation_token(token=token)
		calls.append(("sync", token))

	def reload_after_release(*, _raise=True, **_kwargs):
		with pytest.raises(AppsStateTokenError, match="active lease"):
			bench.apps.validate_mutation_token(token=acquired_tokens[0])
		calls.append(("reload", _raise))

	monkeypatch.setattr(bench.apps, "mutation", count_mutation)
	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(bench, "validate_app_uninstall", lambda _app: None)
	monkeypatch.setattr(bench.apps, "sync", sync)
	monkeypatch.setattr(bench, "reload", reload_after_release)

	bench.uninstall("demo", no_backup=True)

	assert len(acquired_tokens) == 1
	token = acquired_tokens[0]
	assert calls == [
		("construct", bench, False),
		("uninstall", token),
		("remove", token, True),
		("sync", token),
		("reload", False),
	]
	assert bench.apps.apps == ["frappe"]


def test_bench_apps_append_remains_a_self_owned_public_operation(
	tmp_path, monkeypatch
):
	bench = Bench.__wrapped__(str(_bench_root(tmp_path)))
	acquired_tokens = []
	calls = []
	real_mutation = bench.apps.mutation

	@contextmanager
	def count_mutation():
		with real_mutation() as token:
			acquired_tokens.append(token)
			yield token

	class FakeApp:
		app_name = "demo"

		def __init__(self):
			self.bench = bench

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("get", token))

		def install(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			calls.append(("install", token))

	def sync(*, token, **_kwargs):
		bench.apps.validate_mutation_token(token=token)
		calls.append(("sync", token))

	monkeypatch.setattr(bench.apps, "mutation", count_mutation)
	monkeypatch.setattr(bench.apps, "sync", sync)

	bench.apps.append(FakeApp())

	assert len(acquired_tokens) == 1
	token = acquired_tokens[0]
	assert calls == [("get", token), ("install", token), ("sync", token)]
	assert bench.apps.apps == ["demo"]


@pytest.mark.parametrize("adapter", ["add", "remove"])
def test_bench_apps_adapter_rejects_app_from_another_bench_instance(
	tmp_path, adapter
):
	root = _bench_root(tmp_path)
	owner = Bench.__wrapped__(str(root))
	other = Bench.__wrapped__(str(root))
	owner.apps.apps = ["demo"] if adapter == "remove" else []
	calls = []

	class ForeignApp:
		app_name = "demo"
		bench = other

		def get(self, *, token):
			calls.append(("get", token))

		def install(self, *, token):
			calls.append(("install", token))

		def uninstall(self, *, token):
			calls.append(("uninstall", token))

		def remove(self, no_backup=False, *, token):
			calls.append(("remove", token, no_backup))

	with owner.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="different Bench instance"):
			if adapter == "add":
				owner.apps.add(ForeignApp(), token=token)
			else:
				owner.apps.remove(ForeignApp(), token=token)

	assert calls == []
	assert owner.apps.apps == (["demo"] if adapter == "remove" else [])


@pytest.mark.parametrize("adapter", ["add", "remove"])
def test_bench_apps_adapter_rejects_foreign_repository_token_before_side_effects(
	tmp_path, adapter
):
	target = Bench.__wrapped__(str(_bench_root(tmp_path / "target")))
	foreign = Bench.__wrapped__(str(_bench_root(tmp_path / "foreign")))
	target.apps.apps = ["demo"] if adapter == "remove" else []
	calls = []

	class TargetApp:
		app_name = "demo"

		@property
		def bench(self):
			calls.append(("bench", None))
			return target

		def get(self, *, token):
			calls.append(("get", token))

		def install(self, *, token):
			calls.append(("install", token))

		def uninstall(self, *, token):
			calls.append(("uninstall", token))

		def remove(self, no_backup=False, *, token):
			calls.append(("remove", token, no_backup))

	with foreign.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="different Bench"):
			if adapter == "add":
				target.apps.add(TargetApp(), token=token)
			else:
				target.apps.remove(TargetApp(), token=token)

	assert calls == []
	assert target.apps.apps == (["demo"] if adapter == "remove" else [])


def test_forced_uninstall_preserves_invalid_remote_compatibility(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	calls = []
	tokens = []

	class FakeApp:
		def __init__(self, name, bench=None, to_clone=True):
			self.app_name = name
			self.bench = bench

		def uninstall(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			tokens.append(token)
			calls.append("uninstall")
			raise InvalidRemoteException("expected force-only compatibility path")

		def remove(self, no_backup=False, *, token):
			raise AssertionError("remove followed a failed uninstall")

	def sync(*, token, **_kwargs):
		bench.apps.validate_mutation_token(token=token)
		assert token is tokens[0]
		calls.append("sync")

	def reload_after_release(*_args, **_kwargs):
		with pytest.raises(AppsStateTokenError, match="active lease"):
			bench.apps.validate_mutation_token(token=tokens[0])
		calls.append("reload")

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(
		bench,
		"validate_app_uninstall",
		lambda _app: (_ for _ in ()).throw(
			AssertionError("forced uninstall performed installed-app validation")
		),
	)
	monkeypatch.setattr(bench.apps, "sync", sync)
	monkeypatch.setattr(bench, "reload", reload_after_release)

	bench.uninstall("demo", force=True)

	assert calls == ["uninstall", "sync", "reload"]
	assert bench.apps.apps == ["frappe", "demo"]


def test_bench_install_failure_releases_lease_without_final_sync(
	tmp_path, monkeypatch
):
	bench = Bench.__wrapped__(str(_bench_root(tmp_path)))
	calls = []
	tokens = []

	class FailingApp:
		def __init__(self, name, branch=None, bench=None):
			self.app_name = name
			self.bench = bench

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			tokens.append(token)
			calls.append("get")

		def install(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			assert token is tokens[0]
			calls.append("install")
			raise RuntimeError("injected install failure")

	monkeypatch.setattr(app_module, "App", FailingApp)
	monkeypatch.setattr(
		bench.apps,
		"sync",
		lambda **_kwargs: (_ for _ in ()).throw(
			AssertionError("final sync followed a failed install")
		),
	)

	with pytest.raises(RuntimeError, match="injected install failure"):
		bench.install("demo")

	assert calls == ["get", "install"]
	assert bench.apps.apps == []
	with pytest.raises(AppsStateTokenError, match="active lease"):
		bench.apps.validate_mutation_token(token=tokens[0])


def test_bench_uninstall_failure_skips_sync_and_reload(tmp_path, monkeypatch):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	calls = []
	tokens = []

	class FailingApp:
		def __init__(self, name, bench=None, to_clone=True):
			self.app_name = name
			self.bench = bench

		def uninstall(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			tokens.append(token)
			calls.append("uninstall")

		def remove(self, no_backup=False, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			assert token is tokens[0]
			calls.append("remove")
			raise RuntimeError("injected removal failure")

	monkeypatch.setattr(app_module, "App", FailingApp)
	monkeypatch.setattr(bench, "validate_app_uninstall", lambda _app: None)
	monkeypatch.setattr(
		bench.apps,
		"sync",
		lambda **_kwargs: (_ for _ in ()).throw(
			AssertionError("sync followed a failed removal")
		),
	)
	monkeypatch.setattr(
		bench,
		"reload",
		lambda **_kwargs: (_ for _ in ()).throw(
			AssertionError("reload followed a failed removal")
		),
	)

	with pytest.raises(RuntimeError, match="injected removal failure"):
		bench.uninstall("demo")

	assert calls == ["uninstall", "remove"]
	assert bench.apps.apps == ["frappe", "demo"]
	with pytest.raises(AppsStateTokenError, match="active lease"):
		bench.apps.validate_mutation_token(token=tokens[0])


@pytest.mark.parametrize("adapter", ["add", "remove"])
def test_bench_apps_adapter_revalidates_after_failing_side_effect(
	tmp_path, adapter
):
	root = _bench_root(tmp_path)
	bench = Bench.__wrapped__(str(root))
	bench.apps.apps = ["demo"] if adapter == "remove" else []
	calls = []

	def invalidate_lease():
		(root / "sites").rename(root / "replaced-sites")
		(root / "sites").mkdir()
		raise RuntimeError("side effect failed after replacing sites")

	class FailingApp:
		app_name = "demo"

		def __init__(self):
			self.bench = bench

		def get(self, *, token):
			calls.append(("get", token))
			invalidate_lease()

		def install(self, *, token):
			calls.append(("install", token))

		def uninstall(self, *, token):
			calls.append(("uninstall", token))
			invalidate_lease()

		def remove(self, no_backup=False, *, token):
			calls.append(("remove", token, no_backup))

	with bench.apps.mutation() as token:
		with pytest.raises(AppsStateTokenError, match="filesystem identity"):
			if adapter == "add":
				bench.apps.add(FailingApp(), token=token)
			else:
				bench.apps.remove(FailingApp(), token=token)

	assert [call[0] for call in calls] == [
		"get" if adapter == "add" else "uninstall"
	]
	assert bench.apps.apps == (["demo"] if adapter == "remove" else [])


def test_bench_install_publishes_one_coherent_manifest_generation(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	bench = Bench.__wrapped__(str(root))
	adapter_tokens = []
	published_tokens = []
	real_publish = bench.apps.repository.publish

	class FakeApp:
		def __init__(self, name, branch=None, bench=None):
			self.app_name = name
			self.bench = bench

		def get(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			adapter_tokens.append(token)
			_make_frappe_app(root, self.app_name)

		def install(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			adapter_tokens.append(token)

	def record_publish(apps, states, *, token):
		bench.apps.validate_mutation_token(token=token)
		published_tokens.append(token)
		return real_publish(apps, states, token=token)

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda app, _bench: f"{app}-1.0"
	)
	monkeypatch.setattr(bench.apps.repository, "publish", record_publish)

	bench.install("demo")

	assert len(published_tokens) == 1
	assert adapter_tokens == [published_tokens[0], published_tokens[0]]
	assert (root / "sites" / "apps.txt").read_text(encoding="utf-8") == (
		"frappe\ndemo"
	)
	states = json.loads((root / "sites" / "apps.json").read_text(encoding="utf-8"))
	assert list(states) == ["frappe", "demo"]
	assert [states[app]["version"] for app in states] == [
		"frappe-1.0",
		"demo-1.0",
	]
	assert not (root / "sites" / ".apps-state.pending.json").exists()
	with pytest.raises(AppsStateTokenError, match="active lease"):
		bench.apps.validate_mutation_token(token=published_tokens[0])


def test_bench_uninstall_publishes_one_coherent_manifest_generation(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda app, _bench: f"{app}-1.0"
	)
	bench.apps.sync()
	adapter_tokens = []
	published_tokens = []
	reload_calls = []
	real_publish = bench.apps.repository.publish

	class FakeApp:
		def __init__(self, name, bench=None, to_clone=True):
			self.app_name = name
			self.bench = bench

		def uninstall(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			adapter_tokens.append(token)

		def remove(self, no_backup=False, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			adapter_tokens.append(token)
			(root / "apps" / self.app_name).rename(root / "removed-demo")

	def record_publish(apps, states, *, token):
		bench.apps.validate_mutation_token(token=token)
		published_tokens.append(token)
		return real_publish(apps, states, token=token)

	def reload_after_release(*_args, **_kwargs):
		with pytest.raises(AppsStateTokenError, match="active lease"):
			bench.apps.validate_mutation_token(token=published_tokens[0])
		reload_calls.append(True)

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(bench, "validate_app_uninstall", lambda _app: None)
	monkeypatch.setattr(bench.apps.repository, "publish", record_publish)
	monkeypatch.setattr(bench, "reload", reload_after_release)

	bench.uninstall("demo")

	assert len(published_tokens) == 1
	assert adapter_tokens == [published_tokens[0], published_tokens[0]]
	assert reload_calls == [True]
	assert (root / "sites" / "apps.txt").read_text(encoding="utf-8") == "frappe"
	states = json.loads((root / "sites" / "apps.json").read_text(encoding="utf-8"))
	assert list(states) == ["frappe"]
	assert states["frappe"]["version"] == "frappe-1.0"
	assert not (root / "sites" / ".apps-state.pending.json").exists()


def test_uninstall_validation_uses_refreshed_apps_inside_owner_lease(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	bench.apps.apps = []
	tokens = []
	observations = []
	real_mutation = bench.apps.mutation

	@contextmanager
	def capture_mutation():
		with real_mutation() as token:
			tokens.append(token)
			yield token

	def validate_inside_lease(_app):
		active = bool(tokens)
		if active:
			bench.apps.validate_mutation_token(token=tokens[0])
		observations.append((active, list(bench.apps.apps)))
		raise RuntimeError("stop after validating owner boundary")

	monkeypatch.setattr(bench.apps, "mutation", capture_mutation)
	monkeypatch.setattr(bench, "validate_app_uninstall", validate_inside_lease)

	with pytest.raises(RuntimeError, match="stop after validating"):
		bench.uninstall("demo")

	assert observations == [(True, ["frappe", "demo"])]
	with pytest.raises(AppsStateTokenError, match="active lease"):
		bench.apps.validate_mutation_token(token=tokens[0])


def test_forced_uninstall_refreshes_stale_membership_before_removal(
	tmp_path, monkeypatch
):
	root = _bench_root(tmp_path)
	_make_frappe_app(root, "frappe")
	_make_frappe_app(root, "demo")
	bench = Bench.__wrapped__(str(root))
	bench.apps.apps = []

	class FakeApp:
		def __init__(self, name, bench=None, to_clone=True):
			self.app_name = name
			self.bench = bench

		def uninstall(self, *, token):
			self.bench.apps.validate_mutation_token(token=token)

		def remove(self, no_backup=False, *, token):
			self.bench.apps.validate_mutation_token(token=token)
			(root / "apps" / self.app_name).rename(root / "removed-demo")

	monkeypatch.setattr(app_module, "App", FakeApp)
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda app, _bench: f"{app}-1.0"
	)
	monkeypatch.setattr(
		bench,
		"validate_app_uninstall",
		lambda _app: (_ for _ in ()).throw(
			AssertionError("force path performed installed-app validation")
		),
	)
	monkeypatch.setattr(bench, "reload", lambda **_kwargs: None)

	bench.uninstall("demo", force=True)

	assert bench.apps.apps == ["frappe"]
	assert (root / "sites" / "apps.txt").read_text(encoding="utf-8") == "frappe"
	assert list(
		json.loads((root / "sites" / "apps.json").read_text(encoding="utf-8"))
	) == ["frappe"]


def test_initialize_apps_skips_dotted_worktrees(tmp_path):
	root = _bench_root(tmp_path)
	for name in ("frappe", "demo", "demo.worktree"):
		_make_frappe_app(root, name)

	apps = Bench.__wrapped__(str(root)).apps
	apps.initialize_apps(require_frappe=True)
	assert list(apps) == ["frappe", "demo"]
