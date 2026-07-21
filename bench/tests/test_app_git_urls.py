import os
import subprocess

import pytest

import bench.app as app_module
from bench.app import App
from bench.bench import Bench
from bench.utils.git import GitUrlParseError


@pytest.mark.parametrize(
	(
		"url",
		"host",
		"port",
		"namespace",
		"repository",
		"uses_ssh",
	),
	[
		(
			"https://git.example.com/group/subgroup/repo.name.git",
			"git.example.com",
			None,
			("group", "subgroup"),
			"repo.name",
			False,
		),
		(
			"ssh://deploy@git.example.com:2222/org/repo.git",
			"git.example.com",
			2222,
			("org",),
			"repo",
			True,
		),
		(
			"deploy@git.example.com:team/repo.git",
			"git.example.com",
			None,
			("team",),
			"repo",
			True,
		),
		(
			"ssh://git@[2001:db8::1]:2200/org/repo.git",
			"2001:db8::1",
			2200,
			("org",),
			"repo",
			True,
		),
	],
)
def test_app_meta_consumes_structured_git_url(
	tmp_path,
	monkeypatch,
	url,
	host,
	port,
	namespace,
	repository,
	uses_ssh,
):
	monkeypatch.chdir(tmp_path)
	app = App.__wrapped__(url, bench=None)

	assert app.url == url
	assert app.name == url
	assert app.remote_server == host
	assert app.remote_port == port
	assert app.namespace == namespace
	assert app.org == "/".join(namespace)
	assert app.repo == repository
	assert app.app_name == repository
	assert app.use_ssh is uses_ssh


@pytest.mark.parametrize(
	("leaf", "repository"),
	[
		("repo.name", "repo.name"),
		("repo.GIT", "repo.GIT"),
		("repo.git.backup", "repo.git.backup"),
		("repo.git.git", "repo.git"),
	],
)
def test_app_meta_removes_only_terminal_lowercase_dot_git(
	tmp_path, monkeypatch, leaf, repository
):
	monkeypatch.chdir(tmp_path)
	app = App.__wrapped__(f"https://git.example.com/org/{leaf}", bench=None)

	assert app.repo == repository
	assert app.app_name == repository


def test_app_meta_preserves_authenticated_execution_url_without_repr_leak(
	tmp_path, monkeypatch
):
	monkeypatch.chdir(tmp_path)
	password = "transport-password"
	url = f"https://oauth-user:{password}@git.example.com/org/repo.git"

	app = App.__wrapped__(url, bench=None)

	assert app.url == url
	assert password not in repr(app)
	assert password not in repr(app.git_url)


@pytest.mark.parametrize(
	"url",
	[
		"https://git.example.com/org/repo.git#secret-fragment",
		" https://git.example.com/org/repo.git",
		"\x01HTTPS://git.example.com/org/repo.git",
		"git+ssh://git.example.com/org/repo.git",
		"ssh://git@example.com:not-a-port/org/repo.git",
	],
)
def test_app_meta_fails_closed_for_malformed_remote_url(
	tmp_path, monkeypatch, url
):
	monkeypatch.chdir(tmp_path)
	monkeypatch.setattr(
		app_module,
		"fetch_details_from_tag",
		lambda *_args, **_kwargs: pytest.fail("malformed URL became a name tag"),
	)

	with pytest.raises(GitUrlParseError) as error:
		App.__wrapped__(url, bench=None)

	assert "secret-fragment" not in str(error.value)


def test_mounted_repository_remote_uses_structured_parser(tmp_path, monkeypatch):
	repository = tmp_path / "mounted repo"
	repository.mkdir()
	subprocess.run(["git", "init"], cwd=repository, check=True, capture_output=True)
	remote = "ssh://deploy@git.example.com:2222/group/sub/repo.name.git"
	subprocess.run(
		["git", "remote", "add", "upstream", remote],
		cwd=repository,
		check=True,
		capture_output=True,
	)
	monkeypatch.chdir(tmp_path)

	app = App.__wrapped__(str(repository), bench=None)

	assert app.on_disk
	assert app.remote_server == "git.example.com"
	assert app.remote_port == 2222
	assert app.namespace == ("group", "sub")
	assert app.org == "group/sub"
	assert app.repo == "repo.name"


@pytest.mark.parametrize("spelling", ["absolute", "relative", "file-url"])
def test_local_repository_spellings_keep_mounted_semantics(
	tmp_path, monkeypatch, spelling
):
	repository = tmp_path / "local repo.with-dots"
	repository.mkdir()
	subprocess.run(["git", "init"], cwd=repository, check=True, capture_output=True)
	monkeypatch.chdir(tmp_path)
	name = {
		"absolute": str(repository),
		"relative": repository.name,
		"file-url": repository.as_uri(),
	}[spelling]

	app = App.__wrapped__(name, bench=None)

	assert app.on_disk
	assert app.mount_path == str(repository.resolve())
	assert app.app_name == repository.name
	assert app.url == str(repository.resolve())


@pytest.mark.parametrize("remote_spelling", ["file-url", "absolute", "relative"])
def test_mounted_repository_accepts_local_path_remote(
	tmp_path, monkeypatch, remote_spelling
):
	repository = tmp_path / "mounted repo"
	remote = tmp_path / "source repo.git"
	for path in (repository, remote):
		path.mkdir()
		subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
	remote_url = {
		"file-url": remote.as_uri(),
		"absolute": str(remote),
		"relative": os.path.relpath(remote, repository),
	}[remote_spelling]
	subprocess.run(
		["git", "remote", "add", "upstream", remote_url],
		cwd=repository,
		check=True,
		capture_output=True,
	)
	monkeypatch.chdir(tmp_path)

	app = App.__wrapped__(str(repository), bench=None)

	assert app.on_disk
	assert app.app_name == repository.name
	assert app.repo == "source repo"
	assert app.url == str(repository)


def test_mounted_repository_rejects_malformed_network_remote(tmp_path, monkeypatch):
	repository = tmp_path / "mounted repo"
	repository.mkdir()
	subprocess.run(["git", "init"], cwd=repository, check=True, capture_output=True)
	subprocess.run(
		[
			"git",
			"remote",
			"add",
			"upstream",
			"ssh://git@example.com:not-a-port/org/repo.git",
		],
		cwd=repository,
		check=True,
		capture_output=True,
	)
	monkeypatch.chdir(tmp_path)

	with pytest.raises(GitUrlParseError):
		App.__wrapped__(str(repository), bench=None)


def test_bound_app_is_repo_probe_uses_original_bench_after_chdir(
	tmp_path, monkeypatch
):
	target = tmp_path / "target bench"
	decoy = tmp_path / "decoy bench"
	for root in (target, decoy):
		for relative in ("apps", "sites", "config", "logs", "config/pids"):
			(root / relative).mkdir(parents=True, exist_ok=True)
	(target / "apps" / "demo").mkdir()
	(decoy / "apps" / "demo").mkdir()
	(decoy / "apps" / "demo" / "sentinel").write_text(
		"decoy", encoding="utf-8"
	)
	print(f"temporary test root: {tmp_path.resolve()}")
	assert (target / "apps" / "demo").resolve().is_relative_to(tmp_path.resolve())
	subprocess.run(
		["git", "init"],
		cwd=target / "apps" / "demo",
		check=True,
		capture_output=True,
	)
	monkeypatch.chdir(target)
	bench = Bench.__wrapped__(".")
	monkeypatch.chdir(decoy)

	app = App.__wrapped__("demo", bench=bench)

	assert app.is_repo is True
	assert app.from_apps is True
	assert app.mount_path == str((target / "apps" / "demo").resolve())
	assert (decoy / "apps" / "demo" / "sentinel").read_text(
		encoding="utf-8"
	) == "decoy"
