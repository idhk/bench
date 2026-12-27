import io
import os
import tarfile
from datetime import date
from types import SimpleNamespace

import pytest

import bench.app as app_module
from bench.app import App
from bench.bench import Bench
from bench.exceptions import AppInstallationError
from bench.utils.app import check_existing_dir, get_app_name
from bench.utils.paths import SymlinkPathError, UnsafePathError
from bench.utils.state import AppsStateReadError


def _make_bench(root):
	for relative in ("apps", "sites", "config", "logs", "config/pids"):
		(root / relative).mkdir(parents=True, exist_ok=True)
	return root


def _assert_tmp_target(tmp_path, target):
	tmp_root = tmp_path.resolve()
	candidate = app_module.Path(os.path.abspath(target))
	print(f"temporary test root: {tmp_root}")
	assert candidate.is_relative_to(tmp_root)
	return candidate


def _bound_app(bench, name="demo"):
	app = object.__new__(App.__wrapped__)
	app.bench = bench
	app.app_name = name
	app.name = name
	app.repo = name
	app.from_apps = True
	app.on_disk = True
	return app


def test_app_remove_uses_bound_bench_instead_of_cwd(tmp_path, monkeypatch):
	target = _make_bench(tmp_path / "target bench")
	other = _make_bench(tmp_path / "cwd bench")
	(target / "apps" / "demo").mkdir()
	(other / "apps" / "demo").mkdir()
	(target / "apps" / "demo" / "target.txt").write_text("target", encoding="utf-8")
	(other / "apps" / "demo" / "other.txt").write_text("other", encoding="utf-8")
	bench = Bench.__wrapped__(str(target))
	app = _bound_app(bench)
	monkeypatch.chdir(other)
	_assert_tmp_target(tmp_path, target / "apps" / "demo")

	with bench.apps.mutation() as token:
		app.remove(no_backup=True, token=token)

	assert not (target / "apps" / "demo").exists()
	assert (other / "apps" / "demo" / "other.txt").read_text(encoding="utf-8") == "other"


def test_app_archive_is_bound_to_target_and_avoids_collision(tmp_path, monkeypatch):
	target = _make_bench(tmp_path / "target bench")
	other = _make_bench(tmp_path / "cwd bench")
	active = target / "apps" / "demo"
	active.mkdir()
	(active / "target.txt").write_text("target", encoding="utf-8")
	existing_archive = target / "archived" / "apps" / f"demo-{date.today()}"
	existing_archive.mkdir(parents=True)
	(existing_archive / "old.txt").write_text("old", encoding="utf-8")
	bench = Bench.__wrapped__(str(target))
	app = _bound_app(bench)
	monkeypatch.chdir(other)
	_assert_tmp_target(tmp_path, active)
	_assert_tmp_target(tmp_path, target / "archived" / "apps")

	with bench.apps.mutation() as token:
		app.remove(token=token)

	new_archive = target / "archived" / "apps" / f"demo-{date.today()}_1"
	assert (new_archive / "target.txt").read_text(encoding="utf-8") == "target"
	assert (existing_archive / "old.txt").read_text(encoding="utf-8") == "old"
	assert not (other / "archived").exists()


@pytest.mark.parametrize("spelling", ["relative", "dotdot", "trailing", "absolute"])
def test_app_remove_canonicalizes_supported_bench_spellings(
	tmp_path, monkeypatch, spelling
):
	parent = tmp_path / "parent"
	target = _make_bench(parent / "target bench")
	active = target / "apps" / "demo"
	active.mkdir()
	(active / "sentinel").write_text("safe", encoding="utf-8")
	monkeypatch.chdir(parent)
	bench_path = {
		"relative": "target bench",
		"dotdot": os.path.join("sibling", "..", "target bench"),
		"trailing": f"target bench{os.sep}",
		"absolute": str(target),
	}[spelling]
	if spelling == "dotdot":
		(parent / "sibling").mkdir()
	bench = Bench.__wrapped__(bench_path)
	app = _bound_app(bench)
	_assert_tmp_target(tmp_path, active)

	with bench.apps.mutation() as token:
		app.remove(no_backup=True, token=token)

	assert not active.exists()


def test_app_remove_unlinks_leaf_symlink_without_following_target(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	legacy_cwd = _make_bench(tmp_path / "legacy cwd")
	legacy_app = legacy_cwd / "apps" / "demo"
	legacy_app.mkdir()
	legacy_sentinel = legacy_app / "sentinel"
	legacy_sentinel.write_text("legacy", encoding="utf-8")
	referent = tmp_path / "external app"
	referent.mkdir()
	(referent / "sentinel").write_text("preserve", encoding="utf-8")
	(root / "apps" / "demo").symlink_to(referent, target_is_directory=True)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	monkeypatch.chdir(legacy_cwd)
	_assert_tmp_target(tmp_path, root / "apps" / "demo")
	_assert_tmp_target(tmp_path, legacy_app)

	with bench.apps.mutation() as token:
		app.remove(no_backup=True, token=token)

	assert not (root / "apps" / "demo").exists()
	assert (referent / "sentinel").read_text(encoding="utf-8") == "preserve"
	assert legacy_sentinel.read_text(encoding="utf-8") == "legacy"


@pytest.mark.parametrize(
	"name",
	["", ".", "..", "nested/app", r"nested\\app", None],
	ids=["empty", "dot", "dotdot", "nested", "backslash", "absolute"],
)
def test_app_remove_rejects_non_component_names(tmp_path, monkeypatch, name):
	root = _make_bench(tmp_path / "bench")
	monkeypatch.chdir(tmp_path)
	if name is None:
		name = str(tmp_path / "absolute-app")
	target = _assert_tmp_target(tmp_path, root / "apps" / name)
	target.mkdir(parents=True, exist_ok=True)
	sentinel = target / "preserve.txt"
	sentinel.write_text("preserve", encoding="utf-8")
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench, name=name)

	with bench.apps.mutation() as token:
		with pytest.raises(UnsafePathError, match="one path component"):
			app.remove(no_backup=True, token=token)

	assert sentinel.read_text(encoding="utf-8") == "preserve"


def test_app_remove_rejects_symlink_ancestor_in_bench_path(tmp_path):
	real_parent = tmp_path / "real parent"
	root = _make_bench(real_parent / "bench")
	(root / "apps" / "demo").mkdir()
	alias_parent = tmp_path / "alias parent"
	alias_parent.symlink_to(real_parent, target_is_directory=True)
	bench = Bench.__wrapped__(str(alias_parent / "bench"))
	_assert_tmp_target(tmp_path, alias_parent / "bench" / "apps" / "demo")

	with pytest.raises(AppsStateReadError, match="layout is unavailable"):
		with bench.apps.mutation():
			pass

	assert (root / "apps" / "demo").is_dir()


def test_get_cached_unlinks_leaf_symlink_before_extracting(tmp_path, monkeypatch):
	root = _make_bench(tmp_path / "bench")
	referent = tmp_path / "external app"
	referent.mkdir()
	(referent / "sentinel").write_text("preserve", encoding="utf-8")
	(root / "apps" / "demo").symlink_to(referent, target_is_directory=True)
	payload_root = tmp_path / "payload"
	(payload_root / "demo").mkdir(parents=True)
	(payload_root / "demo" / "from-cache").write_text("cache", encoding="utf-8")
	cache_path = tmp_path / "demo.tar"
	with tarfile.open(cache_path, "w") as archive:
		archive.add(payload_root / "demo", arcname="demo")

	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, root / "apps" / "demo")

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token)

	assert (referent / "sentinel").read_text(encoding="utf-8") == "preserve"
	assert (root / "apps" / "demo" / "from-cache").read_text(encoding="utf-8") == "cache"
	assert not (root / "apps" / "demo").is_symlink()


@pytest.mark.parametrize(
	"extra_arcname",
	["extra", "demo/../extra"],
	ids=["extra-top-level", "dotdot"],
)
def test_get_cached_rejects_extra_top_level_before_writing_apps(
	tmp_path, monkeypatch, extra_arcname
):
	root = _make_bench(tmp_path / "bench")
	existing = root / "apps" / "demo"
	existing.mkdir()
	(existing / "sentinel").write_text("original", encoding="utf-8")
	payload_root = tmp_path / "payload"
	(payload_root / "demo").mkdir(parents=True)
	(payload_root / "demo" / "replacement").write_text(
		"replacement", encoding="utf-8"
	)
	(payload_root / "extra").mkdir()
	(payload_root / "extra" / "unexpected").write_text(
		"unexpected", encoding="utf-8"
	)
	cache_path = tmp_path / "demo.tar"
	with tarfile.open(cache_path, "w") as archive:
		archive.add(payload_root / "demo", arcname="demo")
		archive.add(payload_root / "extra", arcname=extra_arcname)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, existing)
	_assert_tmp_target(tmp_path, root / "apps" / "extra")

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert (existing / "sentinel").read_text(encoding="utf-8") == "original"
	assert not (existing / "replacement").exists()
	assert not (root / "apps" / "extra").exists()


def test_get_cached_rejects_archive_that_would_overwrite_sibling(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	existing = root / "apps" / "demo"
	existing.mkdir()
	(existing / "sentinel").write_text("original", encoding="utf-8")
	sibling = root / "apps" / "sibling"
	sibling.mkdir()
	(sibling / "sentinel").write_text("preserve", encoding="utf-8")
	payload_root = tmp_path / "payload"
	(payload_root / "demo").mkdir(parents=True)
	(payload_root / "demo" / "replacement").write_text(
		"replacement", encoding="utf-8"
	)
	replacement = payload_root / "overwrite"
	replacement.write_text("overwritten", encoding="utf-8")
	cache_path = tmp_path / "demo.tar"
	with tarfile.open(cache_path, "w") as archive:
		archive.add(payload_root / "demo", arcname="demo")
		archive.add(replacement, arcname="sibling/sentinel")
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, existing)
	_assert_tmp_target(tmp_path, sibling)

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert (existing / "sentinel").read_text(encoding="utf-8") == "original"
	assert not (existing / "replacement").exists()
	assert (sibling / "sentinel").read_text(encoding="utf-8") == "preserve"


def test_get_cached_rejects_non_directory_app_root_before_writing(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	existing = root / "apps" / "demo"
	existing.mkdir()
	(existing / "sentinel").write_text("original", encoding="utf-8")
	cache_path = tmp_path / "demo.tar"
	payload = b"not a directory"
	with tarfile.open(cache_path, "w") as archive:
		root_file = tarfile.TarInfo("demo")
		root_file.size = len(payload)
		root_file.mode = 0o644
		archive.addfile(root_file, io.BytesIO(payload))
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, existing)

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert existing.is_dir()
	assert (existing / "sentinel").read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("limit", ["count", "size"])
def test_get_cached_rejects_resource_limit_before_deleting_existing_app(
	tmp_path, monkeypatch, limit
):
	root = _make_bench(tmp_path / "bench")
	existing = root / "apps" / "demo"
	existing.mkdir()
	(existing / "sentinel").write_text("original", encoding="utf-8")
	cache_path = tmp_path / "demo.tar"
	cache_path.write_bytes(b"archive placeholder")
	member = tarfile.TarInfo("demo/payload")
	if limit == "count":
		monkeypatch.setattr(app_module, "_APP_CACHE_MEMBER_COUNT_LIMIT", 1)
		members = [member, member]
	else:
		monkeypatch.setattr(app_module, "_APP_CACHE_MEMBER_SIZE_LIMIT", 1)
		member.size = 2
		members = [member]

	class LimitArchive:
		def __init__(self):
			self.extract_called = False

		def __enter__(self):
			return self

		def __exit__(self, *_args):
			return False

		def getmembers(self):
			return members

		def extractall(self, path, *, members, filter):
			self.extract_called = True
			for archive_member in members:
				filter(archive_member, path)

	archive = LimitArchive()
	monkeypatch.setattr(app_module.tarfile, "open", lambda *_args, **_kwargs: archive)
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	_assert_tmp_target(tmp_path, existing)

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert archive.extract_called is False
	assert existing.is_dir()
	assert (existing / "sentinel").read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize(
	("link_type", "link_target"),
	[
		pytest.param(tarfile.SYMTYPE, "../sibling", id="symlink"),
		pytest.param(tarfile.LNKTYPE, "sibling/sentinel", id="hardlink"),
	],
)
def test_get_cached_rejects_links_outside_app_before_writing(
	tmp_path, monkeypatch, link_type, link_target
):
	root = _make_bench(tmp_path / "bench")
	existing = root / "apps" / "demo"
	existing.mkdir()
	(existing / "sentinel").write_text("original", encoding="utf-8")
	sibling = root / "apps" / "sibling"
	sibling.mkdir()
	(sibling / "sentinel").write_text("sibling", encoding="utf-8")
	external = root / "external"
	external.mkdir()
	(external / "sentinel").write_text("external", encoding="utf-8")
	cache_path = tmp_path / "demo.tar"
	with tarfile.open(cache_path, "w") as archive:
		directory = tarfile.TarInfo("demo")
		directory.type = tarfile.DIRTYPE
		directory.mode = 0o755
		archive.addfile(directory)
		link = tarfile.TarInfo("demo/escape")
		link.type = link_type
		link.linkname = link_target
		archive.addfile(link)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, existing)
	_assert_tmp_target(tmp_path, sibling)
	_assert_tmp_target(tmp_path, external)

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert (existing / "sentinel").read_text(encoding="utf-8") == "original"
	assert not (existing / "escape").exists()
	assert (sibling / "sentinel").read_text(encoding="utf-8") == "sibling"
	assert (external / "sentinel").read_text(encoding="utf-8") == "external"


@pytest.mark.parametrize(
	("link_type", "link_name", "link_target"),
	[
		pytest.param(
			tarfile.SYMTYPE,
			"demo/sub/link",
			"../target",
			id="symlink",
		),
		pytest.param(
			tarfile.LNKTYPE,
			"demo/hard",
			"demo/target",
			id="hardlink",
		),
	],
)
def test_get_cached_allows_links_that_remain_inside_app(
	tmp_path, monkeypatch, link_type, link_name, link_target
):
	root = _make_bench(tmp_path / "bench")
	cache_path = tmp_path / "demo.tar"
	payload = b"payload"
	with tarfile.open(cache_path, "w") as archive:
		for directory_name in ("demo", "demo/sub"):
			directory = tarfile.TarInfo(directory_name)
			directory.type = tarfile.DIRTYPE
			directory.mode = 0o755
			archive.addfile(directory)
		target = tarfile.TarInfo("demo/target")
		target.size = len(payload)
		target.mode = 0o644
		archive.addfile(target, io.BytesIO(payload))
		link = tarfile.TarInfo(link_name)
		link.type = link_type
		link.linkname = link_target
		archive.addfile(link)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	_assert_tmp_target(tmp_path, root / "apps" / "demo")

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token)

	assert (root / "apps" / link_name).read_bytes() == payload


def test_get_cached_failed_extraction_removes_only_partial_app(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	sibling = root / "apps" / "sibling"
	sibling.mkdir()
	(sibling / "sentinel").write_text("sibling", encoding="utf-8")
	external = tmp_path / "external"
	external.mkdir()
	(external / "sentinel").write_text("external", encoding="utf-8")
	cache_root = tmp_path / "cache"
	cache_root.mkdir()
	cache_path = cache_root / "demo.tar"
	cache_path.write_bytes(b"test archive placeholder")
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	monkeypatch.setattr(
		app_module,
		"validate_cache_and_get_path",
		lambda _app_name, _cache_key: cache_path,
	)
	monkeypatch.setattr(
		app_module, "get_bench_cache_path", lambda *_args, **_kwargs: cache_root
	)

	class PartialArchive:
		def __enter__(self):
			return self

		def __exit__(self, *_args):
			return False

		def getmembers(self):
			return [tarfile.TarInfo("demo")]

		def extractall(self, path, **_kwargs):
			partial = app_module.Path(path) / "demo"
			partial.mkdir()
			(partial / "partial").write_text("partial", encoding="utf-8")
			raise OSError("injected extraction failure")

	monkeypatch.setattr(
		app_module.tarfile,
		"open",
		lambda *_args, **_kwargs: PartialArchive(),
	)
	_assert_tmp_target(tmp_path, root / "apps" / "demo")
	_assert_tmp_target(tmp_path, sibling)
	_assert_tmp_target(tmp_path, external)

	with bench.apps.mutation() as token:
		assert app.get_cached(token=token) is False

	assert not (root / "apps" / "demo").exists()
	assert (sibling / "sentinel").read_text(encoding="utf-8") == "sibling"
	assert (external / "sentinel").read_text(encoding="utf-8") == "external"


def test_set_cache_rejects_leaf_symlink_without_following_target(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	cache_root = tmp_path / "cache"
	cache_root.mkdir()
	monkeypatch.setattr(
		app_module, "get_bench_cache_path", lambda *_args, **_kwargs: cache_root
	)
	referent = tmp_path / "external app"
	(referent / "frontend" / "node_modules").mkdir(parents=True)
	(referent / "frontend" / "node_modules" / "sentinel").write_text(
		"preserve", encoding="utf-8"
	)
	(root / "apps" / "demo").symlink_to(referent, target_is_directory=True)
	bench = Bench.__wrapped__(str(root))
	app = _bound_app(bench)
	app.cache_key = "cache-key"
	_assert_tmp_target(tmp_path, root / "apps" / "demo")
	_assert_tmp_target(tmp_path, cache_root)

	assert app.set_cache() is False
	assert (
		(referent / "frontend" / "node_modules" / "sentinel").read_text(
			encoding="utf-8"
		)
		== "preserve"
	)


def test_remove_unused_node_modules_rejects_symlink_leaf(tmp_path):
	app_root = tmp_path / "app"
	project = app_root / "frontend"
	project.mkdir(parents=True)
	(project / "package.json").write_text(
		'{"scripts": {"build": "vite build"}}', encoding="utf-8"
	)
	referent = tmp_path / "external node modules"
	referent.mkdir()
	(referent / "sentinel").write_text("preserve", encoding="utf-8")
	(project / "node_modules").symlink_to(referent, target_is_directory=True)
	_assert_tmp_target(tmp_path, project / "node_modules")

	with pytest.raises(SymlinkPathError, match="symlink leaf"):
		app_module.remove_unused_node_modules(app_root)

	assert (referent / "sentinel").read_text(encoding="utf-8") == "preserve"


def test_install_resolved_deps_delegates_confirmed_removal_to_bound_app(
	tmp_path, monkeypatch
):
	root = _make_bench(tmp_path / "bench")
	(root / "apps" / "demo").mkdir()
	bench = Bench.__wrapped__(str(root))
	bench.apps.states = {
		"demo": {"resolution": {"branch": "main"}},
	}
	calls = []
	resolved_app = SimpleNamespace(
		tag="other",
		name="demo",
		remove=lambda **kwargs: calls.append(("remove", kwargs)),
		update_app_state=lambda **kwargs: calls.append(("state", kwargs)),
		install_resolved_apps=lambda **kwargs: calls.append(("install", kwargs)),
	)
	monkeypatch.setattr(app_module.click, "confirm", lambda _message: True)

	with bench.apps.mutation() as token:
		app_module.install_resolved_deps(
			bench,
			{"demo": resolved_app},
			bench_path=str(root),
			token=token,
		)

	assert calls == [
		("state", {"token": token}),
		("remove", {"no_backup": True, "token": token}),
		(
			"install",
			{"skip_assets": False, "verbose": False, "token": token},
		),
	]


def test_get_app_name_rejects_declared_name_that_escapes_apps(tmp_path):
	root = _make_bench(tmp_path / "bench")
	source = root / "apps" / "folder"
	source.mkdir()
	(source / "pyproject.toml").write_text(
		'[project]\nname = "../outside"\n', encoding="utf-8"
	)
	bench = Bench.__wrapped__(str(root))
	_assert_tmp_target(tmp_path, source)
	_assert_tmp_target(tmp_path, root / "outside")

	with bench.apps.mutation() as token:
		with pytest.raises(
			AppInstallationError, match="App package name is invalid"
		) as error:
			get_app_name(
				str(root),
				"folder",
				bench_apps=bench.apps,
				token=token,
			)

	assert "../outside" not in str(error.value)
	assert source.is_dir()
	assert not (root / "outside").exists()


def test_check_existing_dir_rejects_non_component_repo_name(tmp_path):
	root = _make_bench(tmp_path / "bench")

	with pytest.raises(UnsafePathError, match="one path component"):
		check_existing_dir(str(root), "../outside")
