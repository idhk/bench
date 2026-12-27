import base64
import logging
from collections import OrderedDict
from types import SimpleNamespace

import pytest
import requests
from click.testing import CliRunner

import bench.app as app_module
import bench.utils.app as app_utils
from bench.app import App
from bench.bench import Bench
from bench.exceptions import (
	DependencyAuthenticationError,
	DependencyCycleError,
	DependencyHTTPError,
	DependencyParseError,
	DependencyResolutionError,
	DependencyTransportError,
)


class _GraphApp:
	def __init__(self, name, graph, calls):
		self.name = name
		self.app_name = name
		self.url = f"https://example.invalid/org/{name}.git"
		self.branch = "main"
		self.tag = "main"
		self.remote_server = "example.invalid"
		self.remote_port = None
		self.namespace = ("org",)
		self.repo = name
		self.on_disk = False
		self.from_apps = False
		self.required_by = None
		self.local_resolution = []
		self._graph = graph
		self._calls = calls

	def _get_dependencies(self):
		self._calls[self.name] = self._calls.get(self.name, 0) + 1
		return self._graph[self.name]


def _resolve_graph(monkeypatch, graph, root="A"):
	calls = {}
	created = {}
	validated = []

	def app_factory(name, bench=None):
		if name not in created:
			created[name] = _GraphApp(name, graph, calls)
		return created[name]

	monkeypatch.setattr(app_module, "App", app_factory)
	monkeypatch.setattr(
		app_module,
		"is_valid_frappe_branch",
		lambda url, branch: validated.append((url, branch)),
	)
	root_app = app_factory(root)
	return (
		app_module.make_resolution_plan(root_app, object()),
		created,
		calls,
		validated,
	)


def test_resolution_plan_is_dependency_first(monkeypatch):
	resolution, apps, calls, _validated = _resolve_graph(
		monkeypatch,
		{"A": ["B"], "B": ["C"], "C": []},
	)

	assert list(resolution) == ["C", "B", "A"]
	assert calls == {"A": 1, "B": 1, "C": 1}
	assert apps["A"].local_resolution == ["B"]
	assert apps["B"].local_resolution == ["C"]
	assert apps["C"].local_resolution == []


def test_resolution_plan_traverses_shared_dependency_once(monkeypatch):
	resolution, _apps, calls, validated = _resolve_graph(
		monkeypatch,
		{"A": ["B", "C"], "B": ["D"], "C": ["D"], "D": []},
	)

	assert list(resolution) == ["D", "B", "C", "A"]
	assert calls == {"A": 1, "B": 1, "D": 1, "C": 1}
	assert validated.count(("https://example.invalid/org/D.git", "main")) == 1


@pytest.mark.parametrize(
	("first", "second"),
	[
		(
			("git.example.com", ("org-one",), "main"),
			("git.example.com", ("org-two",), "main"),
		),
		(
			("git-one.example", ("org",), "main"),
			("git-two.example", ("org",), "main"),
		),
		(
			("git.example.com", ("org",), "main"),
			("git.example.com", ("org",), "develop"),
		),
	],
)
def test_resolution_plan_rejects_same_name_with_different_identity(
	monkeypatch, first, second
):
	secret = "identity-secret-marker"
	root = _GraphApp("root", {"root": []}, {})
	root._get_dependencies = lambda: ["first", "second"]

	def dependency(source, raw_name):
		host, namespace, ref = source
		app = _GraphApp("shared", {"shared": []}, {})
		app.name = raw_name
		app.url = raw_name
		app.remote_server = host
		app.namespace = namespace
		app.branch = app.tag = ref
		app._get_dependencies = lambda: []
		return app

	apps = {
		"first": dependency(
			first,
			f"https://oauth-user:{secret}@{first[0]}/{first[1][0]}/shared.git",
		),
		"second": dependency(
			second,
			f"https://oauth-user:{secret}@{second[0]}/{second[1][0]}/shared.git",
		),
	}
	monkeypatch.setattr(app_module, "App", lambda name, bench=None: apps[name])
	monkeypatch.setattr(app_module, "is_valid_frappe_branch", lambda *_args: None)

	with pytest.raises(DependencyResolutionError) as error:
		app_module.make_resolution_plan(root, object())

	assert secret not in str(error.value)
	assert secret not in repr(error.value)


def test_real_name_tags_with_different_orgs_are_identity_conflicts(monkeypatch):
	graph = {
		"root-org/root@main": [
			"org-one/shared@main",
			"org-two/shared@main",
		],
		"org-one/shared@main": [],
		"org-two/shared@main": [],
	}
	App.cache_clear()
	monkeypatch.setattr(
		App.__wrapped__, "_get_dependencies", lambda app: graph[app.name]
	)
	monkeypatch.setattr(app_module, "is_valid_frappe_branch", lambda *_args: None)
	root = App("root-org/root@main", bench=None)

	with pytest.raises(DependencyResolutionError):
		app_module.make_resolution_plan(root, None)

	App.cache_clear()


def test_real_name_tag_same_identity_diamond_resolves_once(monkeypatch):
	graph = {
		"root-org/root@main": ["org/left@main", "org/right@main"],
		"org/left@main": ["org/shared@main"],
		"org/right@main": ["org/shared@main"],
		"org/shared@main": [],
	}
	calls = {}
	validated = []

	def dependencies(app):
		calls[app.name] = calls.get(app.name, 0) + 1
		return graph[app.name]

	App.cache_clear()
	monkeypatch.setattr(App.__wrapped__, "_get_dependencies", dependencies)
	monkeypatch.setattr(
		app_module,
		"is_valid_frappe_branch",
		lambda url, branch: validated.append((url, branch)),
	)
	root = App("root-org/root@main", bench=None)

	resolution = app_module.make_resolution_plan(root, None)

	assert list(resolution) == ["shared", "left", "right", "root"]
	assert calls["org/shared@main"] == 1
	assert sum("/shared.git" in url for url, _branch in validated) == 1
	App.cache_clear()


def test_get_app_resolution_display_uses_canonical_safe_labels(
	tmp_path, monkeypatch, capsys
):
	secret = "resolution-secret-marker"
	root = tmp_path / "bench"
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)

	class FakeApp:
		def __init__(self, name, branch=None, bench=None, **_kwargs):
			self.name = name
			self.url = name
			self.repo = self.app_name = "demo"
			self.tag = branch
			self.required_by = None
			self.bench = bench

	root_app = FakeApp(
		f"https://oauth-user:{secret}@git.example.com/org/demo.git"
	)
	dependency = FakeApp(
		f"https://oauth-user:{secret}@git.example.com/org/shared.git"
	)
	dependency.app_name = dependency.repo = "shared"
	dependency.required_by = root_app.name
	resolution = OrderedDict((app.app_name, app) for app in (dependency, root_app))
	monkeypatch.setattr(app_module, "App", lambda *_args, **_kwargs: root_app)
	monkeypatch.setattr(
		app_module, "make_resolution_plan", lambda _app, _bench: resolution
	)
	calls = []
	monkeypatch.setattr(
		app_module, "install_resolved_deps", lambda *_args, **kwargs: calls.append(kwargs)
	)

	app_module.get_app(
		root_app.name,
		bench_path=str(root),
		resolve_deps=True,
		overwrite=True,
	)
	assert len(calls) == 1
	assert calls[0]["overwrite"] is True
	assert calls[0]["token"] is not None

	rendered = capsys.readouterr().out
	assert secret not in rendered
	assert "shared" in rendered
	assert "demo" in rendered


def test_install_resolved_deps_consumes_dependency_first_order(tmp_path, monkeypatch):
	root = tmp_path / "bench"
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)
	bench = Bench.__wrapped__(str(root))
	calls = []
	resolution = OrderedDict()
	for name in ("C", "B", "A"):
		resolution[name] = SimpleNamespace(
			install_resolved_apps=lambda _name=name, **_kwargs: calls.append(_name)
		)
	monkeypatch.setattr(
		app_utils,
		"check_existing_dir",
		lambda _bench_path, repo_name: (False, str(root / "apps" / repo_name)),
	)

	with bench.apps.mutation() as token:
		app_module.install_resolved_deps(
			bench,
			resolution,
			bench_path=str(root),
			token=token,
		)

	assert calls == ["C", "B", "A"]


@pytest.mark.parametrize(
	("graph", "path"),
	[
		({"A": ["A"]}, ("A", "A")),
		({"A": ["B"], "B": ["A"]}, ("A", "B", "A")),
		(
			{"root": ["A"], "A": ["B"], "B": ["A"]},
			("A", "B", "A"),
		),
	],
)
def test_resolution_plan_reports_complete_cycle_path(
	monkeypatch, graph, path
):
	root = "root" if "root" in graph else "A"
	with pytest.raises(DependencyCycleError) as error:
		_resolve_graph(monkeypatch, graph, root=root)

	assert error.value.path == path
	assert str(error.value) == "dependency cycle detected"


def test_required_apps_parser_distinguishes_genuine_no_dependencies():
	assert app_utils.required_apps_from_hooks("app_name = 'demo'\n") == []
	assert app_utils.required_apps_from_hooks("required_apps = []\n") == []


def test_required_apps_parser_supports_assignment_and_augmentation():
	contents = """
required_apps = ["org/first"]
required_apps += ("org/second@main",)
"""

	assert app_utils.required_apps_from_hooks(contents) == [
		"org/first",
		"org/second@main",
	]


@pytest.mark.parametrize(
	"contents",
	[
		"required_apps = [",
		"required_apps = dynamic_value",
		"required_apps = [1]",
		"required_apps -= ['org/app']",
	],
)
def test_required_apps_parser_fails_closed_on_malformed_metadata(contents):
	with pytest.raises(DependencyParseError) as error:
		app_utils.required_apps_from_hooks(contents)

	assert error.value.__cause__ is None
	assert error.value.__context__ is None


def test_local_dependency_metadata_classifies_io_and_decode_errors(tmp_path):
	with pytest.raises(DependencyTransportError) as missing:
		app_utils.required_apps_from_hooks(str(tmp_path / "missing.py"), local=True)
	assert missing.value.__cause__ is None
	assert missing.value.__context__ is None

	invalid_utf8 = tmp_path / "hooks.py"
	invalid_utf8.write_bytes(b"\xff")
	with pytest.raises(DependencyParseError) as invalid:
		app_utils.required_apps_from_hooks(str(invalid_utf8), local=True)
	assert invalid.value.__cause__ is None
	assert invalid.value.__context__ is None


def test_app_dependency_discovery_does_not_swallow_typed_failure(monkeypatch):
	app = object.__new__(App.__wrapped__)
	app.on_disk = False
	app.org = "org"
	app.repo = "demo"
	app.tag = "main"
	app.branch = "main"
	monkeypatch.setattr(
		app_utils,
		"get_required_deps",
		lambda *_args, **_kwargs: (_ for _ in ()).throw(DependencyTransportError()),
	)

	with pytest.raises(DependencyTransportError):
		app._get_dependencies()


class _Response:
	def __init__(self, status_code=200, payload=None, json_error=None):
		self.status_code = status_code
		self._payload = payload
		self._json_error = json_error

	def json(self):
		if self._json_error is not None:
			raise self._json_error
		return self._payload


def _encoded_response(contents):
	return _Response(
		payload={
			"encoding": "base64",
			"content": base64.b64encode(contents).decode("ascii"),
		}
	)


def test_get_required_deps_uses_bounded_request_and_decodes_utf8(monkeypatch):
	app_utils.get_required_deps.cache_clear()
	calls = []
	monkeypatch.setattr(
		requests,
		"get",
		lambda **kwargs: calls.append(kwargs) or _encoded_response(b"required_apps = []\n"),
	)

	assert app_utils.get_required_deps("org", "demo", "main") == "required_apps = []\n"
	assert calls == [
		{
			"url": "https://api.github.com/repos/org/demo/contents/demo/hooks.py",
			"params": {"ref": "main"},
			"timeout": (5, 30),
		}
	]


@pytest.mark.parametrize("status", [401, 403])
def test_get_required_deps_classifies_authentication_failure(monkeypatch, status):
	app_utils.get_required_deps.cache_clear()
	monkeypatch.setattr(requests, "get", lambda **_kwargs: _Response(status_code=status))

	with pytest.raises(DependencyAuthenticationError) as error:
		app_utils.get_required_deps("org", "demo", "secret-ref")

	assert error.value.status_code == status
	assert error.value.__cause__ is None
	assert error.value.__context__ is None
	assert "secret-ref" not in str(error.value)


@pytest.mark.parametrize("status", [404, 429, 500])
def test_get_required_deps_classifies_other_http_failures(monkeypatch, status):
	app_utils.get_required_deps.cache_clear()
	monkeypatch.setattr(requests, "get", lambda **_kwargs: _Response(status_code=status))

	with pytest.raises(DependencyHTTPError) as error:
		app_utils.get_required_deps("org", "demo", "secret-ref")

	assert type(error.value) is DependencyHTTPError
	assert error.value.status_code == status
	assert error.value.__cause__ is None
	assert error.value.__context__ is None


@pytest.mark.parametrize("status", [True, False, "500", None, 99, 600])
def test_get_required_deps_rejects_invalid_status_values(monkeypatch, status):
	app_utils.get_required_deps.cache_clear()
	monkeypatch.setattr(requests, "get", lambda **_kwargs: _Response(status_code=status))

	with pytest.raises(DependencyParseError) as error:
		app_utils.get_required_deps("org", "demo", "secret-ref")

	assert error.value.__cause__ is None
	assert error.value.__context__ is None


def test_http_failure_does_not_render_secret_ref_or_response_body(
	monkeypatch, caplog
):
	app_utils.get_required_deps.cache_clear()
	secret = "http-secret-marker"
	response = _Response(status_code=404)
	response.text = f"private response body {secret}"
	monkeypatch.setattr(requests, "get", lambda **_kwargs: response)
	caplog.set_level(logging.DEBUG)

	with pytest.raises(DependencyHTTPError) as error:
		app_utils.get_required_deps("org", "demo", f"private-ref-{secret}")

	rendered = str(error.value) + repr(error.value) + caplog.text
	assert secret not in rendered
	assert error.value.__cause__ is None
	assert error.value.__context__ is None


def test_get_app_cli_returns_nonzero_without_rendering_dependency_secret(
	monkeypatch, caplog
):
	from bench.commands.make import get_app as get_app_command

	secret = "cli-dependency-secret-marker"

	def fail_without_network(*_args, **kwargs):
		assert kwargs["resolve_deps"] is True
		raise DependencyHTTPError(404)

	monkeypatch.setattr(app_module, "get_app", fail_without_network)
	caplog.set_level(logging.DEBUG)
	result = CliRunner().invoke(
		get_app_command,
		[
			f"https://oauth-user:{secret}@git.example.com/org/demo.git",
			"--resolve-deps",
		],
		prog_name="get-app",
	)

	assert result.exit_code != 0
	assert isinstance(result.exception, DependencyHTTPError)
	rendered = result.output + caplog.text + str(result.exception)
	assert secret not in rendered


@pytest.mark.parametrize(
	"transport_error",
	[
		requests.Timeout("https://user:password@example.invalid/private"),
		requests.ConnectionError("transport-body-secret"),
	],
)
def test_get_required_deps_drops_transport_exception_chain(
	monkeypatch, transport_error
):
	app_utils.get_required_deps.cache_clear()

	def fail(**_kwargs):
		raise transport_error

	monkeypatch.setattr(requests, "get", fail)
	with pytest.raises(DependencyTransportError) as error:
		app_utils.get_required_deps("org", "demo", "secret-ref")

	assert error.value.__cause__ is None
	assert error.value.__context__ is None
	assert "password" not in str(error.value)
	assert "transport-body-secret" not in str(error.value)


@pytest.mark.parametrize(
	"response",
	[
		_Response(json_error=ValueError("response-body-secret")),
		_Response(payload={"encoding": "base64", "content": "not-base64!"}),
		_Response(
			payload={
				"encoding": "base64",
				"content": base64.b64encode(b"\xff").decode("ascii"),
			}
		),
		_Response(payload={"message": "response-body-secret"}),
	],
)
def test_get_required_deps_drops_parse_exception_and_body(monkeypatch, response):
	app_utils.get_required_deps.cache_clear()
	monkeypatch.setattr(requests, "get", lambda **_kwargs: response)

	with pytest.raises(DependencyParseError) as error:
		app_utils.get_required_deps("org", "demo", "secret-ref")

	assert error.value.__cause__ is None
	assert error.value.__context__ is None
	assert "response-body-secret" not in str(error.value)
