# imports - standard imports
import json
import logging
import os
import posixpath
import re
import stat
import subprocess
import sys
import uuid
import tarfile
import typing
import unicodedata
from collections import OrderedDict
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

# imports - third party imports
import click
import git
import semantic_version as sv

# imports - module imports
import bench
from bench.exceptions import (
	CommandFailedError,
	DependencyCycleError,
	DependencyResolutionError,
)
from bench.utils import (
	UNSET_ARG,
	fetch_details_from_tag,
	get_app_cache_extract_filter,
	get_available_folder_name,
	get_bench_cache_path,
	is_bench_directory,
	is_valid_frappe_branch,
	get_git_version,
	log,
	run_frappe_cmd,
	get_file_md5,
	use_uv,
)
from bench.utils.bench import (
	build_assets,
	get_env_cmd,
	get_node_install_command,
	install_python_dev_dependencies,
)
from bench.utils.process import format_safe_exception, redact_argv, run_checked
from bench.utils.paths import SafePath, UnsafePathError
from bench.utils.git import GitUrlParseError, parse_git_url
from bench.utils.render import step

if typing.TYPE_CHECKING:
	from bench.bench import Bench


logger = logging.getLogger(bench.PROJECT_NAME)

_DISABLED_GIT_TRACE_ENV = {
	"GIT_CURL_VERBOSE",
	"GIT_TRACE",
	"GIT_TRACE_CURL",
	"GIT_TRACE_CURL_NO_DATA",
	"GIT_TRACE_PACK_ACCESS",
	"GIT_TRACE_PACKET",
	"GIT_TRACE_PERFORMANCE",
	"GIT_TRACE_SETUP",
	"GIT_TRACE_SHALLOW",
}

_APP_CACHE_MEMBER_COUNT_LIMIT = 150_000
_APP_CACHE_MEMBER_SIZE_LIMIT = 1_000_000_000


def _require_directory(path: SafePath) -> SafePath:
	if path.identity is None or not stat.S_ISDIR(path.identity.mode):
		raise UnsafePathError(f"path must be a directory: {path.path}")
	return path


def _bench_root(bench_instance) -> SafePath:
	root_argument = getattr(
		bench_instance, "_root_argument", os.path.abspath(bench_instance.name)
	)
	return _require_directory(SafePath.root_argument(root_argument))


def _bench_apps_root(bench_instance) -> SafePath:
	return _require_directory(SafePath.child_component(_bench_root(bench_instance), "apps"))


def _bench_uses_shallow_clone(bench_instance) -> bool:
	from bench.config.common_site_config import get_config

	root = _bench_root(bench_instance)
	root.revalidate()
	config = get_config(root.path)
	if config and (
		config.get("release_bench") or not config.get("shallow_clone")
	):
		return False
	return get_git_version() > 1.9


def _bound_bench_root(bench_instance, supplied_path=None) -> SafePath:
	root = _bench_root(bench_instance)
	if supplied_path is None or os.fspath(supplied_path) == os.fspath(
		bench_instance.name
	):
		return root
	try:
		candidate = SafePath.root_argument(supplied_path)
	except (OSError, UnsafePathError):
		raise ValueError("bench_path must identify the supplied Bench") from None
	if candidate.path != root.path:
		raise ValueError("bench_path must identify the supplied Bench")
	return root


def _app_path_guard(
	bench_instance,
	app_name: str,
	*,
	must_exist: bool,
	allow_leaf_symlink: bool = False,
) -> SafePath:
	return SafePath.child_component(
		_bench_apps_root(bench_instance),
		app_name,
		must_exist=must_exist,
		allow_leaf_symlink=allow_leaf_symlink,
	)


def _ensure_directory_component(anchor: SafePath, component: str) -> SafePath:
	candidate = SafePath.child_component(anchor, component, must_exist=False)
	if candidate.exists:
		return _require_directory(candidate)
	anchor.revalidate()
	candidate.revalidate()
	os.mkdir(candidate.path)
	return _require_directory(SafePath.child_component(anchor, component))


def _next_archive_path(anchor: SafePath, basename: str) -> SafePath:
	for suffix in range(100):
		component = basename if suffix == 0 else f"{basename}_{suffix}"
		candidate = SafePath.child_component(anchor, component, must_exist=False)
		if not candidate.exists:
			return candidate
	raise FileExistsError(f"No available archive path for {basename}")


def _looks_like_remote_url(value: str) -> bool:
	prefix_length = 0
	for character in value:
		if not character.isspace() and unicodedata.category(character)[0] != "C":
			break
		prefix_length += 1
	candidate = value[prefix_length:]
	scheme = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", candidate)
	if scheme:
		return candidate[: candidate.index(":")].casefold() != "file"
	return bool(re.match(r"^[^/@\s]+@[^/:\s]+:", candidate))


def _app_cache_member_parts(value: str) -> tuple[str, ...]:
	if (
		not isinstance(value, str)
		or not value
		or value.startswith("/")
		or "\\" in value
		or any(
			character == "\0" or unicodedata.category(character)[0] == "C"
			for character in value
		)
	):
		raise ValueError("App cache archive has an invalid layout")
	candidate = value[:-1] if value.endswith("/") else value
	parts = tuple(candidate.split("/"))
	if not candidate or any(part in ("", ".", "..") for part in parts):
		raise ValueError("App cache archive has an invalid layout")
	return parts


def _validate_app_cache_members(members, app_name: str) -> None:
	member_count = 0
	total_size = 0
	for member in members:
		member_count += 1
		if member_count > _APP_CACHE_MEMBER_COUNT_LIMIT:
			raise ValueError("App cache archive exceeds resource limits")
		if not isinstance(member.size, int) or member.size < 0:
			raise ValueError("App cache archive has an invalid layout")
		total_size += member.size
		if total_size > _APP_CACHE_MEMBER_SIZE_LIMIT:
			raise ValueError("App cache archive exceeds resource limits")
		parts = _app_cache_member_parts(member.name)
		if parts[0] != app_name:
			raise ValueError("App cache archive has an invalid layout")
		if len(parts) == 1 and not member.isdir():
			raise ValueError("App cache archive has an invalid layout")
		if not (member.issym() or member.islnk()):
			continue
		if (
			not isinstance(member.linkname, str)
			or not member.linkname
			or posixpath.isabs(member.linkname)
			or "\\" in member.linkname
			or any(
				character == "\0" or unicodedata.category(character)[0] == "C"
				for character in member.linkname
			)
		):
			raise ValueError("App cache archive has an invalid layout")
		if member.issym():
			target = posixpath.normpath(
				posixpath.join(posixpath.dirname(member.name), member.linkname)
			)
		else:
			target = posixpath.normpath(member.linkname)
		target_parts = _app_cache_member_parts(target)
		if target_parts[0] != app_name:
			raise ValueError("App cache archive has an invalid layout")
	if member_count == 0:
		raise ValueError("App cache archive has an invalid layout")


def _file_url_path(value: str) -> str | None:
	parts = urlparse(value)
	if parts.scheme.casefold() != "file":
		return None
	if (
		parts.params
		or parts.query
		or parts.fragment
		or parts.username is not None
		or parts.password is not None
		or parts.hostname not in (None, "", "localhost")
	):
		raise GitUrlParseError("file URL is not an unambiguous local path")
	path = unquote(parts.path)
	if (
		not path
		or not os.path.isabs(path)
		or any(
			character == "\0" or unicodedata.category(character)[0] == "C"
			for character in path
		)
	):
		raise GitUrlParseError("file URL is not an unambiguous local path")
	return os.path.abspath(path)


def _file_remote_identity(
	value: str, *, relative_to: str
) -> tuple[str, str] | None:
	path = _file_url_path(value)
	if path is None:
		if _looks_like_remote_url(value) or urlparse(value).scheme:
			return None
		if not value or any(
			character == "\0" or unicodedata.category(character)[0] == "C"
			for character in value
		):
			raise GitUrlParseError("local Git remote is not an unambiguous path")
		path = (
			os.path.abspath(value)
			if os.path.isabs(value)
			else os.path.abspath(os.path.join(relative_to, value))
		)
	repository = os.path.basename(os.path.normpath(path)).removesuffix(".git")
	if not repository:
		raise GitUrlParseError("file URL does not name a repository")
	return os.path.basename(os.path.dirname(os.path.normpath(path))), repository


def _safe_app_label(app) -> str:
	if isinstance(app, str):
		try:
			return parse_git_url(app).repository
		except GitUrlParseError:
			return redact_argv([app])[0]

	for attribute in ("app_name", "repo"):
		candidate = getattr(app, attribute, None)
		if isinstance(candidate, str) and candidate:
			return redact_argv([candidate])[0]
	return "application"


def _git_env_without_tracing() -> dict[str, str]:
	trace_names = _DISABLED_GIT_TRACE_ENV | {
		name for name in os.environ if name.startswith("GIT_TRACE2")
	}
	return {name: "0" for name in trace_names}


def _dependency_identity(app) -> tuple:
	ref = getattr(app, "tag", None) or getattr(app, "branch", None)
	if (
		(getattr(app, "on_disk", False) or getattr(app, "from_apps", False))
		and getattr(app, "git_url", None) is None
	):
		return ("local", os.path.realpath(os.fspath(app.mount_path)), ref)
	namespace = tuple(getattr(app, "namespace", ()))
	if not namespace:
		org = getattr(app, "org", "")
		namespace = tuple(component for component in str(org).split("/") if component)
	return (
		"remote",
		str(getattr(app, "remote_server", "")).casefold(),
		getattr(app, "remote_port", None),
		namespace,
		getattr(app, "repo", None),
		ref,
	)


class AppMeta:
	def __init__(self, name: str, branch: str | None = None, to_clone: bool = True):
		"""
		name (str): This could look something like
				1. https://github.com/frappe/healthcare.git
				2. git@github.com:frappe/healthcare.git
				3. frappe/healthcare@develop
				4. healthcare
				5. healthcare@develop, healthcare@v15.0.0

		References for Version Identifiers:
		 * https://www.python.org/dev/peps/pep-0440/#version-specifiers
		 * https://docs.npmjs.com/about-semantic-versioning

		class Healthcare(AppConfig):
				dependencies = [{"frappe/erpnext": "~15.0.0"}]
		"""
		self.git_url = None
		self._git_url_error = None
		try:
			self.git_url = parse_git_url(name)
		except GitUrlParseError as error:
			if _looks_like_remote_url(name):
				self._git_url_error = error
		self.name = self.git_url.original if self.git_url else name.rstrip("/")
		self.remote_server = "github.com"
		self.remote_port = None
		self.remote_user = None
		self.remote_scheme = "https"
		self.namespace = ()
		self.to_clone = to_clone
		self.on_disk = False
		self.use_ssh = False
		self.from_apps = False
		self.is_url = False
		self.branch = branch
		self.app_name = None
		self.git_repo = None
		file_path = _file_url_path(self.name)
		self.mount_path = file_path or os.path.abspath(
			os.path.join(urlparse(self.name).netloc, urlparse(self.name).path)
		)
		self._bound_app_guard = None
		bench_instance = getattr(self, "bench", None)
		bound_component = False
		if bench_instance is not None:
			try:
				candidate = _app_path_guard(
					bench_instance,
					self.name,
					must_exist=False,
					allow_leaf_symlink=True,
				)
			except (OSError, UnsafePathError):
				pass
			else:
				bound_component = True
				if candidate.exists:
					candidate.revalidate()
					self._bound_app_guard = candidate
					self.mount_path = str(candidate.path)
		if self._bound_app_guard is not None:
			self.is_repo = is_git_repo(app_path=self.mount_path)
		elif bench_instance is not None and bound_component:
			self.is_repo = True
		else:
			legacy_repo_dir = get_repo_dir(self.name)
			self.is_repo = (
				is_git_repo(app_path=legacy_repo_dir)
				if os.path.exists(legacy_repo_dir)
				else True
			)
		self.setup_details()

	def setup_details(self):
		# support for --no-git
		if not self.is_repo:
			if self._bound_app_guard is not None:
				self.from_apps = True
				self.repo = self.app_name = self._bound_app_guard.path.name
			else:
				self.repo = self.app_name = self.name
			return
		# fetch meta from installed apps
		if self._bound_app_guard is not None:
			self._bound_app_guard.revalidate()
			self.mount_path = str(self._bound_app_guard.path)
			self.from_apps = True
			self._setup_details_from_mounted_disk()

		# fetch meta for repo from remote git server - traditional get-app url
		elif self.git_url is not None:
			self.is_url = True
			self.__setup_details_from_git()

		elif self._git_url_error is not None:
			raise self._git_url_error from None

		# fetch meta for repo on mounted disk
		elif os.path.exists(self.mount_path):
			self.on_disk = True
			self._setup_details_from_mounted_disk()

		# fetch meta from new styled name tags & first party apps on github
		else:
			self._setup_details_from_name_tag()

		if self.git_repo:
			self.app_name = os.path.basename(os.path.normpath(self.git_repo.working_tree_dir))
		else:
			self.app_name = self.repo

	def _setup_details_from_mounted_disk(self):
		# If app is a git repo
		self.git_repo = git.Repo(self.mount_path)
		try:
			remote_url = self.git_repo.remotes[0].url
			try:
				self.__setup_details_from_git(remote_url)
			except GitUrlParseError:
				file_identity = _file_remote_identity(
					remote_url, relative_to=self.mount_path
				)
				if file_identity is None:
					raise
				self.org, self.repo = file_identity
				self.tag = self.branch
			if not (self.branch or self.tag):
				self.tag = self.branch = self.git_repo.active_branch.name
		except IndexError:
			self.org, self.repo, self.tag = os.path.split(self.mount_path)[-2:] + (self.branch,)
		except TypeError:
			# faced a "a detached symbolic reference as it points" in case you're in the middle of
			# some git shenanigans
			self.tag = self.branch = None

	def _setup_details_from_name_tag(self):
		using_cached = bool(self.cache_key)
		self.org, self.repo, self.tag = fetch_details_from_tag(self.name, using_cached)
		self.namespace = tuple(
			component for component in self.org.split("/") if component
		)
		self.tag = self.tag or self.branch

	def __setup_details_from_git(self, url=None):
		parsed = parse_git_url(url) if url is not None else self.git_url
		if parsed is None:
			raise GitUrlParseError("Git URL metadata is unavailable")
		self.git_url = parsed
		self.remote_server = parsed.remote.host
		self.remote_port = parsed.remote.port
		self.remote_user = parsed.remote.user
		self.remote_scheme = parsed.remote.scheme
		self.namespace = parsed.namespace
		self.org = "/".join(parsed.namespace)
		self.use_ssh = parsed.form == "scp" or parsed.remote.scheme == "ssh"
		self.tag = self.branch
		self.repo = parsed.repository

	@property
	def url(self):
		if self.is_url:
			return self.git_url.original

		if self.on_disk:
			return self.mount_path

		if self.from_apps:
			return self.name

		if self.use_ssh:
			return self.get_ssh_url()

		return self.get_http_url()

	def get_http_url(self):
		host = f"[{self.remote_server}]" if ":" in self.remote_server else self.remote_server
		port = f":{self.remote_port}" if self.remote_port is not None else ""
		return f"https://{host}{port}/{self.org}/{self.repo}.git"

	def get_ssh_url(self):
		user = self.remote_user or "git"
		if self.remote_port is not None or ":" in self.remote_server:
			host = (
				f"[{self.remote_server}]"
				if ":" in self.remote_server
				else self.remote_server
			)
			port = f":{self.remote_port}" if self.remote_port is not None else ""
			return f"ssh://{user}@{host}{port}/{self.org}/{self.repo}.git"
		return f"{user}@{self.remote_server}:{self.org}/{self.repo}.git"


@lru_cache(maxsize=None)
class App(AppMeta):
	def __init__(
		self,
		name: str,
		branch: str | None = None,
		bench: "Bench | None" = None,
		soft_link: bool = False,
		cache_key=None,
		*args,
		**kwargs,
	):
		self.bench = bench
		self.soft_link = soft_link
		self.required_by = None
		self.local_resolution = []
		self.cache_key = cache_key
		self.pyproject = None
		super().__init__(name, branch, *args, **kwargs)

	@step(title="Fetching App {repo}", success="App {repo} Fetched")
	def get(self, *, token):
		self.bench.apps.validate_mutation_token(token=token)
		apps_root = _bench_apps_root(self.bench)

		if not self.soft_link:
			argv = ["git", "clone"]
			if self.tag:
				argv.extend(["--branch", self.tag])
			if _bench_uses_shallow_clone(self.bench):
				argv.extend(["--depth", "1"])
			argv.extend(["--origin", "upstream", "--", self.url])
		else:
			argv = ["ln", "-s", "--", self.mount_path]

		fetch_txt = f"Getting {self.repo}"
		click.secho(fetch_txt, fg="yellow")
		logger.info(fetch_txt)

		try:
			run_checked(
				argv,
				cwd=apps_root.path,
				env=_git_env_without_tracing() if not self.soft_link else None,
				capture_output=True,
				display=True,
			)
		except Exception as error:
			raise CommandFailedError(
				f"App fetch failed: {format_safe_exception(error)}"
			) from None
		finally:
			self.bench.apps.validate_mutation_token(token=token)

	@step(title="Archiving App {repo}", success="App {repo} Archived")
	def remove(self, no_backup: bool = False, *, token):
		self.bench.apps.validate_mutation_token(token=token)
		active_app = _app_path_guard(
			self.bench,
			self.app_name,
			must_exist=True,
			allow_leaf_symlink=True,
		)

		if active_app.leaf_is_symlink:
			active_app.unlink_leaf()
			log(f"App deleted from apps/{self.app_name}")
		elif no_backup:
			active_app.remove_tree()
			log(f"App deleted from apps/{self.app_name}")
		else:
			root = _bench_root(self.bench)
			archived_root = _ensure_directory_component(root, "archived")
			archived_apps = _ensure_directory_component(archived_root, "apps")
			archived_app = _next_archive_path(
				archived_apps,
				f"{self.app_name}-{date.today()}",
			)
			active_app.revalidate()
			archived_apps.revalidate()
			archived_app.revalidate()
			os.rename(active_app.path, archived_app.path)
			log(
				f"App moved from apps/{self.app_name} "
				f"to archived/apps/{archived_app.path.name}"
			)

		self.from_apps = False
		self.on_disk = False
		self.bench.apps.validate_mutation_token(token=token)

	@step(title="Installing App {repo}", success="App {repo} Installed")
	def install(
		self,
		skip_assets=False,
		verbose=False,
		resolved=False,
		restart_bench=True,
		ignore_resolution=False,
		using_cached=False,
		*,
		token=None,
	):
		import bench.cli
		from bench.utils.app import get_app_name

		if token is None:
			with self.bench.apps.mutation() as owned_token:
				return self.install(
					skip_assets=skip_assets,
					verbose=verbose,
					resolved=resolved,
					restart_bench=restart_bench,
					ignore_resolution=ignore_resolution,
					using_cached=using_cached,
					token=owned_token,
				)
		self.bench.apps.validate_mutation_token(token=token)

		self.validate_app_dependencies()

		verbose = bench.cli.verbose or verbose
		bench_root = _bench_root(self.bench)
		app_name = get_app_name(
			str(bench_root.path),
			self.app_name,
			bench_apps=self.bench.apps,
			token=token,
		)
		if not resolved and self.app_name != "frappe" and not ignore_resolution:
			click.secho(
				f"Ignoring dependencies of {_safe_app_label(self)}. "
				"To install dependencies use --resolve-deps",
				fg="yellow",
			)

		install_app(
			app=app_name,
			tag=self.tag,
			bench_path=str(bench_root.path),
			verbose=verbose,
			skip_assets=skip_assets,
			restart_bench=restart_bench,
			resolution=self.local_resolution,
			using_cached=using_cached,
			bench=self.bench,
			token=token,
		)

	@step(title="Cloning and installing {repo}", success="App {repo} Installed")
	def install_resolved_apps(self, *args, token, **kwargs):
		self.get(token=token)
		self.install(*args, **kwargs, resolved=True, token=token)

	@step(title="Uninstalling App {repo}", success="App {repo} Uninstalled")
	def uninstall(self, *, token):
		self.bench.apps.validate_mutation_token(token=token)
		bench_root = _bench_root(self.bench)
		bench_path = str(bench_root.path)
		python = get_env_cmd("python", bench_path=bench_path)
		if use_uv():
			self.bench.run(
				f"uv pip uninstall {self.app_name} --python {python}",
				cwd=bench_path,
			)
		else:
			self.bench.run(
				f"{python} -m pip uninstall -y {self.app_name}",
				cwd=bench_path,
			)
		self.bench.apps.validate_mutation_token(token=token)

	def _get_dependencies(self):
		from bench.utils.app import get_required_deps, required_apps_from_hooks

		if self.on_disk:
			required_deps = os.path.join(self.mount_path, self.app_name, "hooks.py")
			return required_apps_from_hooks(required_deps, local=True)
		required_deps = get_required_deps(self.org, self.repo, self.tag or self.branch)
		return required_apps_from_hooks(required_deps)

	def update_app_state(self, *, token):
		self.bench.apps.validate_mutation_token(token=token)
		self.bench.apps.sync(
			app_dir=self.app_name,
			app_name=self.app_name,
			branch=self.tag,
			required=self.local_resolution,
			token=token,
		)

	def get_pyproject(self) -> Optional[dict]:
		from bench.utils.app import get_pyproject

		if self.pyproject:
			return self.pyproject

		app_path = _app_path_guard(
			self.bench,
			self.app_name,
			must_exist=False,
			allow_leaf_symlink=True,
		)
		app_path.revalidate()
		pyproject_path = app_path.path / "pyproject.toml"
		self.pyproject = get_pyproject(pyproject_path)
		return self.pyproject

	def validate_app_dependencies(self, throw=False) -> None:
		pyproject = self.get_pyproject() or {}
		deps: Optional[dict] = (
			pyproject.get("tool", {}).get("bench", {}).get("frappe-dependencies")
		)
		if not deps:
			return

		for dep, version in deps.items():
			validate_dependency(self, dep, version, throw=throw)

	"""
	Get App Cache

	Since get-app affects only the `apps`, `env`, and `sites`
	bench sub directories. If we assume deterministic builds
	when get-app is called, the `apps/app_name` sub dir can be
	cached.

	In subsequent builds this would save time by not having to:
	- clone repository
	- install frontend dependencies
	- building frontend assets
	as all of this is contained in the `apps/app_name` sub dir.

	Code that updates the `env` and `sites` subdirs still need
	to be run.
	"""

	def get_app_path(self) -> Path:
		return _app_path_guard(
			self.bench,
			self.app_name,
			must_exist=False,
			allow_leaf_symlink=True,
		).path

	def get_app_cache_temp_path(self, is_compressed=False) -> Path:
		cache_path = get_bench_cache_path("apps")
		ext = "tgz" if is_compressed else "tar"
		tarfile_name = f"{self.app_name}.{uuid.uuid4().hex}.{ext}"
		return cache_path / tarfile_name

	def get_app_cache_hashed_path(self, temp_path: Path) -> Path:
		assert self.cache_key is not None

		ext = temp_path.suffix[1:]
		md5 = get_file_md5(temp_path)
		tarfile_name = f"{self.app_name}.{self.cache_key}.md5-{md5}.{ext}"

		return temp_path.with_name(tarfile_name)

	def get_cached(self, *, token) -> bool:
		self.bench.apps.validate_mutation_token(token=token)
		if not self.cache_key:
			return False

		if not (cache_path := validate_cache_and_get_path(self.app_name, self.cache_key)):
			return False

		mode = "r:gz" if cache_path.suffix.endswith(".tgz") else "r"
		apps_touched = False
		try:
			app_guard = _app_path_guard(
				self.bench,
				self.app_name,
				must_exist=False,
				allow_leaf_symlink=True,
			)
			with tarfile.open(cache_path, mode) as tar:
				members = tar.getmembers()
				_validate_app_cache_members(members, self.app_name)
				self.bench.apps.validate_mutation_token(token=token)
				if app_guard.exists:
					if app_guard.leaf_is_symlink:
						app_guard.unlink_leaf()
					else:
						_require_directory(app_guard).remove_tree()
				apps_touched = True

				click.secho(
					f"Bench app-cache: extracting {self.app_name} from {cache_path.as_posix()}",
				)
				extraction_filter = get_app_cache_extract_filter(
					count_threshold=_APP_CACHE_MEMBER_COUNT_LIMIT,
					size_threshold=_APP_CACHE_MEMBER_SIZE_LIMIT,
				)
				apps_root = _bench_apps_root(self.bench)
				apps_root.revalidate()
				tar.extractall(
					apps_root.path,
					members=members,
					filter=extraction_filter,
				)
				extracted_app = _require_directory(
					_app_path_guard(self.bench, self.app_name, must_exist=True)
				)
				extracted_app.revalidate()
				click.secho(
					f"Bench app-cache: extraction succeeded for {self.app_name}",
					fg="green",
				)
		except Exception:
			message = f"Bench app-cache: extraction failed for {self.app_name}"
			click.secho(
				message,
				fg="yellow",
			)
			logger.warning(message)
			if apps_touched:
				failed_app = _app_path_guard(
					self.bench,
					self.app_name,
					must_exist=False,
					allow_leaf_symlink=True,
				)
				if failed_app.exists:
					if failed_app.leaf_is_symlink:
						failed_app.unlink_leaf()
					elif stat.S_ISDIR(failed_app.identity.mode):
						failed_app.remove_tree()
					else:
						failed_app.revalidate()
						os.unlink(failed_app.path)
			return False

		self.bench.apps.validate_mutation_token(token=token)
		return True

	def set_cache(self, compress_artifacts=False) -> bool:
		if not self.cache_key:
			return False

		app_guard = _app_path_guard(
			self.bench,
			self.app_name,
			must_exist=False,
			allow_leaf_symlink=True,
		)
		if (
			not app_guard.exists
			or app_guard.leaf_is_symlink
			or not stat.S_ISDIR(app_guard.identity.mode)
		):
			return False
		app_path = app_guard.path

		cwd = os.getcwd()
		cache_path = self.get_app_cache_temp_path(compress_artifacts)
		mode = "w:gz" if compress_artifacts else "w"

		message = f"Bench app-cache: caching {self.app_name}"
		if compress_artifacts:
			message += " (compressed)"
		click.secho(message)

		self.prune_app_directory()
		app_guard.revalidate()

		success = False
		os.chdir(app_path.parent)
		try:
			with tarfile.open(cache_path, mode) as tar:
				tar.add(app_path.name)

			hashed_path = self.get_app_cache_hashed_path(cache_path)
			unlink_no_throw(hashed_path)

			cache_path.rename(hashed_path)
			click.secho(
				f"Bench app-cache: caching succeeded for {self.app_name} as {hashed_path.as_posix()}",
				fg="green",
			)

			success = True
		except Exception as exc:
			log(
				f"Bench app-cache: caching failed for {self.app_name} "
				f"{format_safe_exception(exc)}",
				level=3,
			)
			success = False
		finally:
			os.chdir(cwd)
		return success

	def prune_app_directory(self):
		app_guard = _app_path_guard(
			self.bench,
			self.app_name,
			must_exist=False,
			allow_leaf_symlink=True,
		)
		if (
			not app_guard.exists
			or app_guard.leaf_is_symlink
			or not stat.S_ISDIR(app_guard.identity.mode)
		):
			return
		if can_frappe_use_cached(self):
			app_guard.revalidate()
			remove_unused_node_modules(app_guard.path)


def coerce_url_to_name_if_possible(git_url: str, cache_key: str) -> str:
	app_name = os.path.basename(git_url)
	if can_get_cached(app_name, cache_key):
		return app_name
	return git_url


def can_get_cached(app_name: str, cache_key: str) -> bool:
	"""
	Used before App is initialized if passed `git_url` is a
	file URL as opposed to the app name.

	If True then `git_url` can be coerced into the `app_name` and
	checking local remote and fetching can be skipped while keeping
	get-app command params the same.
	"""

	if cache_path := get_app_cache_path(app_name, cache_key):
		return cache_path.exists()

	return False


def can_frappe_use_cached(app: App) -> bool:
	min_frappe = get_required_frappe_version(app)
	if not min_frappe:
		return False

	try:
		return sv.Version(min_frappe) in sv.SimpleSpec(">=15.12.0")
	except ValueError:
		# Passed value is not a version string, it's an expression
		pass

	try:
		"""
		15.12.0 is the first version to support USING_CACHED,
		but there is no way to check the last version without
		support. So it's not possible to have a ">" filter.

		Hence this excludes the first supported version.
		"""
		return sv.Version("15.12.0") not in sv.SimpleSpec(min_frappe)
	except ValueError:
		version_label = redact_argv([str(min_frappe)])[0]
		click.secho(
			f"Bench app-cache: invalid value found for frappe version '{version_label}'",
			fg="yellow",
		)
		# Invalid expression
		return False


def validate_dependency(app: App, dep: str, req_version: str, throw=False) -> None:
	dep_label = _safe_app_label(dep)
	version_label = redact_argv([str(req_version)])[0]
	dep_guard = SafePath.child_component(
		_bench_apps_root(app.bench), dep, must_exist=False
	)
	if dep_guard.identity is None or not stat.S_ISDIR(dep_guard.identity.mode):
		click.secho(
			f"Required frappe-dependency '{dep_label}' not found.", fg="yellow"
		)
		if throw:
			sys.exit(1)
		return
	dep_path = dep_guard.path

	dep_version = get_dep_version(dep, dep_path)
	if not dep_version:
		return

	if sv.Version(dep_version) not in sv.SimpleSpec(req_version):
		installed_label = redact_argv([str(dep_version)])[0]
		click.secho(
			f"Installed frappe-dependency '{dep_label}' version '{installed_label}' "
			f"does not satisfy required version '{version_label}'. "
			f"App '{_safe_app_label(app)}' might not work as expected.",
			fg="yellow",
		)
		if throw:
			click.secho(
				f"Please install '{dep_label}{version_label}' first and retry", fg="red"
			)
			sys.exit(1)


def get_dep_version(dep: str, dep_path: Path) -> Optional[str]:
	from bench.utils.app import get_pyproject

	dep_pp = get_pyproject(str(dep_path / "pyproject.toml"))
	version = dep_pp.get("project", {}).get("version")
	if version:
		return version

	dinit_path = dep_path / dep / "__init__.py"
	if not dinit_path.is_file():
		return None

	with dinit_path.open("r", encoding="utf-8") as dinit:
		for line in dinit:
			if not line.startswith("__version__ =") and not line.startswith("VERSION ="):
				continue

			version = line.split("=")[1].strip().strip("\"'")
			if version:
				return version
			else:
				break

	return None


def get_required_frappe_version(app: App) -> Optional[str]:
	pyproject = app.get_pyproject() or {}

	# Reference: https://github.com/frappe/bench/issues/1524
	req_frappe = (
		pyproject.get("tool", {})
		.get("bench", {})
		.get("frappe-dependencies", {})
		.get("frappe")
	)

	if not req_frappe:
		click.secho(
			"Required frappe version not set in pyproject.toml, "
			"please refer: https://github.com/frappe/bench/issues/1524",
			fg="yellow",
		)

	return req_frappe


def remove_unused_node_modules(app_path: Path) -> None:
	"""
	Erring a bit the side of caution; since there is no explicit way
	to check if node_modules are utilized, this function checks if Vite
	is being used to build the frontend code.

	Since most popular Frappe apps use Vite to build their frontends,
	this method should suffice.

	Note: root package.json is ignored cause those usually belong to
	apps that do not have a build step and so their node_modules are
	utilized during runtime.
	"""

	app_root = _require_directory(SafePath.root_argument(app_path))
	for entry in app_root.path.iterdir():
		project = SafePath.child_component(app_root, entry.name)
		if project.identity is None or not stat.S_ISDIR(project.identity.mode):
			continue

		package_json = SafePath.child_component(
			project, "package.json", must_exist=False
		)
		if package_json.identity is None or not stat.S_ISREG(
			package_json.identity.mode
		):
			continue

		node_modules = SafePath.child_component(
			project, "node_modules", must_exist=False
		)
		if node_modules.identity is None or not stat.S_ISDIR(
			node_modules.identity.mode
		):
			continue

		can_delete = False
		package_json.revalidate()
		with package_json.path.open("r", encoding="utf-8") as f:
			package_metadata = json.loads(f.read())
			build_script = package_metadata.get("scripts", {}).get("build", "")
			can_delete = "vite build" in build_script

		if can_delete:
			click.secho(
				f"Bench app-cache: removing {node_modules.path.as_posix()}",
				fg="yellow",
			)
			node_modules.remove_tree()


def make_resolution_plan(app: App, bench: "Bench"):
	"""
	decide what apps and versions to install and in what order
	"""
	resolution = OrderedDict()
	resolved = set()
	visiting = []
	identities = {}

	def register_identity(current_app):
		app_name = current_app.app_name
		identity = _dependency_identity(current_app)
		if app_name in identities and identities[app_name] != identity:
			raise DependencyResolutionError() from None
		identities[app_name] = identity

	def visit(current_app):
		app_name = current_app.app_name
		register_identity(current_app)
		if app_name in visiting:
			cycle_start = visiting.index(app_name)
			raise DependencyCycleError((*visiting[cycle_start:], app_name))
		if app_name in resolved:
			return

		visiting.append(app_name)
		direct_dependencies = []
		for dependency in current_app._get_dependencies():
			dep_app = App(dependency, bench=bench)
			register_identity(dep_app)
			if dep_app.required_by is None:
				dep_app.required_by = _safe_app_label(current_app)
			if dep_app.app_name not in direct_dependencies:
				direct_dependencies.append(dep_app.app_name)
			if dep_app.app_name in resolved:
				click.secho(
					f"{dep_app.app_name} is already resolved skipping",
					fg="yellow",
				)
				continue
			is_valid_frappe_branch(dep_app.url, dep_app.branch)
			visit(dep_app)

		visiting.pop()
		current_app.local_resolution = direct_dependencies
		resolved.add(app_name)
		resolution[app_name] = current_app

	visit(app)
	return resolution


def get_excluded_apps(bench_path="."):
	try:
		with open(os.path.join(bench_path, "sites", "excluded_apps.txt")) as f:
			return f.read().strip().split("\n")
	except OSError:
		return []


def add_to_excluded_apps_txt(app, bench_path="."):
	if app == "frappe":
		raise ValueError("Frappe app cannot be excluded from update")
	if app not in os.listdir("apps"):
		raise ValueError(f"The app {app} does not exist")
	apps = get_excluded_apps(bench_path=bench_path)
	if app not in apps:
		apps.append(app)
		return write_excluded_apps_txt(apps, bench_path=bench_path)


def write_excluded_apps_txt(apps, bench_path="."):
	with open(os.path.join(bench_path, "sites", "excluded_apps.txt"), "w") as f:
		return f.write("\n".join(apps))


def remove_from_excluded_apps_txt(app, bench_path="."):
	apps = get_excluded_apps(bench_path=bench_path)
	if app in apps:
		apps.remove(app)
		return write_excluded_apps_txt(apps, bench_path=bench_path)


def get_app(
	git_url,
	branch=None,
	bench_path=".",
	skip_assets=False,
	verbose=False,
	overwrite=False,
	soft_link=False,
	init_bench=False,
	resolve_deps=False,
	cache_key=None,
	compress_artifacts=False,
):
	"""bench get-app clones a Frappe App from remote (GitHub or any other git server),
	and installs it on the current bench. This also resolves dependencies based on the
	apps' required_apps defined in the hooks.py file.

	If the bench_path is not a bench directory, a new bench is created named using the
	git_url parameter.
	"""
	import bench as _bench
	import bench.cli as bench_cli
	from bench.bench import Bench
	from bench.utils.app import check_existing_dir

	use_cached_app = False
	bench_exists = is_bench_directory(bench_path)
	metadata_bench = Bench(os.path.abspath(bench_path)) if bench_exists else None
	app = App(
		git_url,
		branch=branch,
		bench=metadata_bench,
		soft_link=soft_link,
		cache_key=cache_key,
	)
	repo_name = app.repo
	branch = app.tag
	bench_setup = False
	restart_bench = not init_bench
	frappe_path, frappe_branch = None, None
	resolution = None

	if resolve_deps:
		resolution = make_resolution_plan(app, metadata_bench)
		click.secho("Following apps will be installed", fg="bright_blue")
		for idx, resolved_app in enumerate(resolution.values(), start=1):
			resolved_label = _safe_app_label(resolved_app)
			required_by = (
				_safe_app_label(resolved_app.required_by)
				if resolved_app.required_by
				else None
			)
			print(
				f"{idx}. {resolved_label} "
				f"{f'(required by {required_by})' if required_by else ''}"
			)

		if "frappe" in resolution:
			# Todo: Make frappe a terminal dependency for all frappe apps.
			frappe_path, frappe_branch = resolution["frappe"].url, resolution["frappe"].tag

	if not bench_exists:
		if not init_bench:
			click.secho(
				f"{os.path.realpath(bench_path)} is not a valid bench directory. "
				"Run with --init-bench if you'd like to create a Bench too.",
				fg="red",
			)
			sys.exit(1)

		from bench.utils.system import init

		bench_path = get_available_folder_name(f"{app.repo}-bench", bench_path)
		final_bench_path = os.path.abspath(bench_path)
		init(
			path=final_bench_path,
			frappe_path=frappe_path,
			frappe_branch=frappe_branch or branch,
		)
		os.chdir(final_bench_path)
		bench_setup = True
	else:
		final_bench_path = os.path.abspath(bench_path)

	bench_path = final_bench_path
	bench = Bench(final_bench_path)
	app.bench = bench
	if resolution is not None:
		for resolved_app in resolution.values():
			resolved_app.bench = bench

	if bench_setup and bench_cli.from_command_line and bench_cli.dynamic_feed:
		_bench.LOG_BUFFER.append(
			{
				"message": f"Fetching App {repo_name}",
				"prefix": click.style("⏼", fg="bright_yellow"),
				"is_parent": True,
				"color": None,
			}
		)

	with bench.apps.mutation() as token:
		if urlparse(git_url).scheme == "file" and cache_key:
			if use_cached_app := app.get_cached(token=token):
				git_url = coerce_url_to_name_if_possible(git_url, cache_key)
				app = App(
					git_url,
					branch=branch,
					bench=bench,
					soft_link=soft_link,
					cache_key=cache_key,
				)
				repo_name = app.repo

		if resolve_deps:
			install_resolved_deps(
				bench,
				resolution,
				bench_path=bench_path,
				skip_assets=skip_assets,
				verbose=verbose,
				overwrite=overwrite,
				token=token,
			)
			return

		if use_cached_app:
			app.install(
				verbose=verbose,
				skip_assets=skip_assets,
				restart_bench=restart_bench,
				using_cached=True,
				token=token,
			)
			return

		dir_already_exists, _cloned_path = check_existing_dir(bench_path, repo_name)
		to_clone = not dir_already_exists

		# application directory already exists
		# prompt user to overwrite it
		if dir_already_exists and (
			overwrite
			or click.confirm(
				f"A directory for the application '{repo_name}' already exists. "
				"Do you want to continue and overwrite it?"
			)
		):
			app.remove(token=token)
			to_clone = True

		if to_clone:
			app.get(token=token)

		if (
			to_clone
			or overwrite
			or click.confirm("Do you want to reinstall the existing application?")
		):
			app.install(
				verbose=verbose,
				skip_assets=skip_assets,
				restart_bench=restart_bench,
				token=token,
			)

		bench.apps.validate_mutation_token(token=token)
		app.set_cache(compress_artifacts)
		bench.apps.validate_mutation_token(token=token)


def install_resolved_deps(
	bench,
	resolution,
	bench_path=".",
	skip_assets=False,
	verbose=False,
	overwrite=False,
	*,
	token,
):
	from bench.utils.app import check_existing_dir

	bench.apps.validate_mutation_token(token=token)

	if "frappe" in resolution:
		# Terminal dependency
		del resolution["frappe"]

	for repo_name, app in resolution.items():
		existing_dir, path_to_app = check_existing_dir(bench_path, repo_name)
		if existing_dir:
			is_compatible = False

			try:
				installed_branch = bench.apps.states[repo_name]["resolution"]["branch"].strip()
			except Exception:
				installed_branch = run_checked(
					["git", "rev-parse", "--abbrev-ref", "HEAD"],
					capture_output=True,
					cwd=path_to_app,
				).stdout.rstrip()
			try:
				if app.tag is None:
					current_remote = run_checked(
						[
							"git",
							"config",
							"--get",
							f"branch.{installed_branch}.remote",
						],
						capture_output=True,
						cwd=path_to_app,
					).stdout.rstrip()

					default_branch = (
						run_checked(
							[
								"git",
								"symbolic-ref",
								"--",
								f"refs/remotes/{current_remote}/HEAD",
							],
							capture_output=True,
							cwd=path_to_app,
						)
						.stdout.rsplit("/", 1)[-1]
						.strip()
				)
					is_compatible = default_branch == installed_branch
				else:
					is_compatible = installed_branch == app.tag
			except Exception:
				is_compatible = False

			prefix = "C" if is_compatible else "Inc"
			click.secho(
				f"{prefix}ompatible version of {repo_name} is already installed",
				fg="green" if is_compatible else "red",
			)
			app.update_app_state(token=token)
			if overwrite or click.confirm(
				f"Do you wish to clone and install the already installed {prefix}ompatible app"
			):
				click.secho(
					f"Removing installed app {_safe_app_label(app)}", fg="yellow"
				)
				app.remove(no_backup=True, token=token)
			else:
				continue
		app.install_resolved_apps(
			skip_assets=skip_assets,
			verbose=verbose,
			token=token,
		)


def new_app(app, no_git=None, bench_path="."):
	if bench.FRAPPE_VERSION in (0, None):
		click.secho(
			f"{os.path.realpath(bench_path)} is not a valid bench directory.",
			fg="red",
		)
		sys.exit(1)

	# For backwards compatibility
	app = app.lower().replace(" ", "_").replace("-", "_")
	if app[0].isdigit() or "." in app:
		click.secho(
			"App names cannot start with numbers(digits) or have dot(.) in them", fg="red"
		)
		return

	apps = os.path.abspath(os.path.join(bench_path, "apps"))
	args = ["make-app", apps, app]
	if no_git:
		if bench.FRAPPE_VERSION < 14:
			click.secho("Frappe v14 or greater is needed for '--no-git' flag", fg="red")
			return
		args.append(no_git)

	logger.info("creating new app %s", _safe_app_label(app))
	run_frappe_cmd(*args, bench_path=bench_path)
	install_app(app, bench_path=bench_path)


def install_app(
	app,
	tag=None,
	bench_path=".",
	verbose=False,
	no_cache=False,
	restart_bench=True,
	skip_assets=False,
	resolution=UNSET_ARG,
	using_cached=False,
	*,
	bench=None,
	token=None,
):
	import bench.cli as bench_cli
	from bench.bench import Bench
	from bench.config.common_site_config import get_config
	from bench.utils.system import get_mariadb_pkgconfig_path, check_pkg_config

	if token is not None and bench is None:
		raise TypeError("bench is required when borrowing a mutation token")
	if bench is None:
		bench = Bench(bench_path)
	bench_root = _bound_bench_root(bench, bench_path)
	bench_path = str(bench_root.path)

	if token is None:
		with bench.apps.mutation() as owned_token:
			return install_app(
				app,
				tag=tag,
				bench_path=bench_path,
				verbose=verbose,
				no_cache=no_cache,
				restart_bench=restart_bench,
				skip_assets=skip_assets,
				resolution=resolution,
				using_cached=using_cached,
				bench=bench,
				token=owned_token,
			)
	bench.apps.validate_mutation_token(token=token)

	install_text = f"Installing {app}"
	click.secho(install_text, fg="yellow")
	logger.info(install_text)

	if resolution == UNSET_ARG:
		resolution = []

	conf = get_config(bench_path)

	verbose = bench_cli.verbose or verbose
	quiet_flag = "" if verbose else "--quiet"
	cache_flag = "--no-cache-dir" if no_cache else ""

	app_guard = _app_path_guard(
		bench,
		app,
		must_exist=False,
		allow_leaf_symlink=True,
	)
	app_guard.revalidate()
	app_path = str(
		app_guard.path.resolve(strict=True)
		if app_guard.leaf_is_symlink
		else app_guard.path
	)
	python = get_env_cmd("python", bench_path=bench_path)

	env = None

	# macOS needs a custom PKG_CONFIG_DIR for frappe v16+
	from bench.utils.app import get_current_frappe_version

	if app == "frappe" and get_current_frappe_version(bench_path) >= 16:
		check_pkg_config()

		if sys.platform == "darwin":
			env = {
				"PKG_CONFIG_PATH": get_mariadb_pkgconfig_path(),
			}

	if use_uv():
		try:
			# Avoid upgrade flag  on a fresh install; see #1683
			bench.run(
				f"uv pip install {quiet_flag} -e {app_path} {cache_flag} --python {python}",
				cwd=bench_path,
				env=env,
			)
		except Exception as e:
			print(
				f"Error occurred during app install: {format_safe_exception(e)}",
				file=sys.stderr,
			)
			sys.exit(167)
	else:
		try:
			bench.run(
				f"{python} -m pip install {quiet_flag} --upgrade -e {app_path} {cache_flag}",
				cwd=bench_path,
				env=env,
			)
		except Exception as e:
			print(
				f"Error occurred during app install: {format_safe_exception(e)}",
				file=sys.stderr,
			)
			sys.exit(167)

	if conf.get("developer_mode"):
		install_python_dev_dependencies(
			apps=app, bench_path=bench_path, verbose=verbose
		)

	if not using_cached and os.path.exists(os.path.join(app_path, "package.json")):
		bench.run(get_node_install_command(app_path, verbose), cwd=app_path)

	bench.apps.validate_mutation_token(token=token)
	bench.apps.sync(
		app_name=app,
		required=resolution,
		branch=tag,
		app_dir=app_path,
		token=token,
	)

	if not skip_assets:
		build_assets(bench_path=bench_path, app=app, using_cached=using_cached)

	if restart_bench:
		# Avoiding exceptions here as production might not be set-up
		# OR we might just be generating docker images.
		reload_bench = (
			bench if os.fspath(bench.name) == bench_path else Bench(bench_path)
		)
		reload_bench.reload(_raise=False)

	bench.apps.validate_mutation_token(token=token)


def pull_apps(apps=None, bench_path=".", reset=False):
	"""Check all apps if there no local changes, pull"""
	from bench.bench import Bench
	from bench.utils.app import get_current_branch, get_remote

	bench = Bench(bench_path)
	rebase = "--rebase" if bench.conf.get("rebase_on_pull") else ""
	apps = apps or bench.apps
	excluded_apps = bench.excluded_apps

	# check for local changes
	if not reset:
		for app in apps:
			if app in excluded_apps:
				print(f"Skipping reset for app {app}")
				continue
			app_dir = get_repo_dir(app, bench_path=bench_path)
			if os.path.exists(os.path.join(app_dir, ".git")):
				out = subprocess.check_output("git status", shell=True, cwd=app_dir)
				out = out.decode("utf-8")
				if not re.search(r"nothing to commit, working (directory|tree) clean", out):
					print(
						f"""

Cannot proceed with update: You have local changes in app "{app}" that are not committed.

Here are your choices:

1. Merge the {app} app manually with "git pull" / "git pull --rebase" and fix conflicts.
2. Temporarily remove your changes with "git stash" or discard them completely
	with "bench update --reset" or for individual repositries "git reset --hard"
3. If your changes are helpful for others, send in a pull request via GitHub and
	wait for them to be merged in the core."""
					)
					sys.exit(1)

	for app in apps:
		if app in excluded_apps:
			print(f"Skipping pull for app {app}")
			continue
		app_dir = get_repo_dir(app, bench_path=bench_path)
		if os.path.exists(os.path.join(app_dir, ".git")):
			remote = get_remote(app)
			if not remote:
				# remote is False, i.e. remote doesn't exist, add the app to excluded_apps.txt
				add_to_excluded_apps_txt(app, bench_path=bench_path)
				print(
					f"Skipping pull for app {app}, since remote doesn't exist, and"
					" adding it to excluded apps"
				)
				continue

			if not bench.conf.get("shallow_clone") or not reset:
				is_shallow = os.path.exists(os.path.join(app_dir, ".git", "shallow"))
				if is_shallow:
					s = " to safely pull remote changes." if not reset else ""
					print(f"Unshallowing {app}{s}")
					bench.run(f"git fetch {remote} --unshallow", cwd=app_dir)

			branch = get_current_branch(app, bench_path=bench_path)
			logger.info("pulling %s", _safe_app_label(app))
			if reset:
				reset_cmd = f"git reset --hard {remote}/{branch}"
				if bench.conf.get("shallow_clone"):
					bench.run(f"git fetch --depth=1 --no-tags {remote} {branch}", cwd=app_dir)
					bench.run(reset_cmd, cwd=app_dir)
					bench.run("git reflog expire --all", cwd=app_dir)
					bench.run("git gc --prune=all", cwd=app_dir)
				else:
					bench.run("git fetch --all", cwd=app_dir)
					bench.run(reset_cmd, cwd=app_dir)
			else:
				bench.run(f"git pull {rebase} {remote} {branch}", cwd=app_dir)
			bench.run('find . -name "*.pyc" -delete', cwd=app_dir)


def use_rq(bench_path):
	bench_path = os.path.abspath(bench_path)
	celery_app = os.path.join(bench_path, "apps", "frappe", "frappe", "celery_app.py")
	return not os.path.exists(celery_app)


def get_repo_dir(app, bench_path="."):
	return os.path.join(bench_path, "apps", app)


def is_git_repo(app_path):
	try:
		git.Repo(app_path, search_parent_directories=False)
		return True
	except git.exc.InvalidGitRepositoryError:
		return False


def install_apps_from_path(path, bench_path="."):
	apps = get_apps_json(path)
	for app in apps:
		get_app(
			app["url"],
			branch=app.get("branch"),
			bench_path=bench_path,
			skip_assets=True,
		)


def get_apps_json(path):
	import requests

	if path.startswith("http"):
		r = requests.get(path)
		return r.json()

	with open(path) as f:
		return json.load(f)


def is_cache_hash_valid(cache_path: Path) -> bool:
	parts = cache_path.name.split(".")
	if len(parts) < 2 or not parts[-2].startswith("md5-"):
		return False

	md5 = parts[-2].split("-")[1]
	return get_file_md5(cache_path) == md5


def unlink_no_throw(path: Path):
	if not path.exists():
		return

	try:
		path.unlink(True)
	except Exception:
		pass


def get_app_cache_path(app_name: str, cache_key: str) -> "Optional[Path]":
	cache_path = get_bench_cache_path("apps")
	glob_pattern = f"{app_name}.{cache_key}.md5-*"

	for app_cache_path in cache_path.glob(glob_pattern):
		return app_cache_path

	return None


def validate_cache_and_get_path(app_name: str, cache_key: str) -> "Optional[Path]":
	if not cache_key:
		return

	if not (cache_path := get_app_cache_path(app_name, cache_key)):
		return

	if not cache_path.is_file():
		click.secho(
			f"Bench app-cache: file check failed for {cache_path.as_posix()}, skipping cache",
			fg="yellow",
		)
		unlink_no_throw(cache_path)
		return

	if not is_cache_hash_valid(cache_path):
		click.secho(
			f"Bench app-cache: hash validation failed for {cache_path.as_posix()}, skipping cache",
			fg="yellow",
		)
		unlink_no_throw(cache_path)
		return

	return cache_path
