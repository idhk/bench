# imports - standard imports
from functools import lru_cache
import os
import re
import shutil
import sys
import logging
from typing import List, MutableSequence, TYPE_CHECKING, Union

# imports - module imports
import bench
from bench.exceptions import AppNotInstalledError, InvalidRemoteException, ValidationError
from bench.config.common_site_config import setup_config
from bench.utils import (
	UNSET_ARG,
	paths_in_bench,
	exec_cmd,
	is_bench_directory,
	is_frappe_app,
	get_cmd_output,
	get_git_version,
	log,
	run_frappe_cmd,
	use_uv,
)
from bench.utils.bench import (
	validate_app_installed_on_sites,
	restart_supervisor_processes,
	restart_systemd_processes,
	restart_process_manager,
	remove_backups_crontab,
	get_venv_path,
	get_env_cmd,
)
from bench.utils.render import job, step
from bench.utils.app import get_app_name, get_current_version
from bench.utils.paths import SafePath
from bench.utils.process import ProcessExecutionError, run_checked
from bench.utils.state import (
	AppsStateInvariantError,
	AppsStateMutationToken,
	AppsStateRepository,
	AppsStateTokenError,
)
from bench.utils.system import get_mariadb_pkgconfig_path, check_pkg_config
from bench.app import is_git_repo


if TYPE_CHECKING:
	from bench.app import App

logger = logging.getLogger(bench.PROJECT_NAME)

_GIT_OBJECT_ID = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


def _parse_git_commit_id(output: str) -> str:
	lines = output.splitlines() if isinstance(output, str) else []
	if len(lines) != 1 or _GIT_OBJECT_ID.fullmatch(lines[0]) is None:
		raise AppsStateInvariantError(
			"Git commit resolution must return exactly one 40- or 64-hex object id"
		)
	return lines[0]


def _validated_git_branch(branch: str, *, cwd: str) -> str:
	if not isinstance(branch, str) or not branch:
		raise AppsStateInvariantError("Git branch name is invalid")
	if branch == "HEAD":
		return branch
	try:
		result = run_checked(
			["git", "check-ref-format", "--branch", branch],
			capture_output=True,
			cwd=cwd,
		)
	except ProcessExecutionError:
		raise AppsStateInvariantError("Git branch name is invalid") from None
	if result.stdout.splitlines() != [branch]:
		raise AppsStateInvariantError("Git branch name is invalid")
	return branch


class Base:
	def run(self, cmd, cwd=None, _raise=True, env=None):
		return exec_cmd(cmd, cwd=cwd or self.cwd, _raise=_raise, env=env)


class Validator:
	def validate_app_uninstall(self, app):
		if app not in self.apps:
			raise AppNotInstalledError(f"No app named {app}")
		validate_app_installed_on_sites(app, bench_path=self.name)


@lru_cache(maxsize=None)
class Bench(Base, Validator):
	def __init__(self, path):
		self.name = path
		self.cwd = os.path.abspath(path)
		self._root_argument = (
			os.fspath(path)
			if os.path.isabs(path)
			else os.path.join(os.getcwd(), os.fspath(path))
		)
		self.exists = is_bench_directory(self.name)

		self.setup = BenchSetup(self)
		self.teardown = BenchTearDown(self)
		self.apps = BenchApps(self)

		self.apps_txt = os.path.join(self.name, "sites", "apps.txt")
		self.excluded_apps_txt = os.path.join(self.name, "sites", "excluded_apps.txt")

	@property
	def python(self) -> str:
		return get_env_cmd("python", bench_path=self.name)

	@property
	def shallow_clone(self) -> bool:
		config = self.conf

		if config:
			if config.get("release_bench") or not config.get("shallow_clone"):
				return False

		return get_git_version() > 1.9

	@property
	def excluded_apps(self) -> List:
		try:
			with open(self.excluded_apps_txt) as f:
				return f.read().strip().split("\n")
		except Exception:
			return []

	@property
	def sites(self) -> List:
		return self._discover_sites(self._safe_root())

	def _safe_root(self) -> SafePath:
		return SafePath.root_argument(self._root_argument)

	def _discover_sites(self, root: SafePath) -> List:
		root.revalidate()
		sites = SafePath.child_component(root, "sites")
		sites.revalidate()
		return [
			path
			for path in os.listdir(sites.path)
			if os.path.exists(sites.path / path / "site_config.json")
		]

	def _validated_empty_drop_root(self) -> SafePath:
		root = self._safe_root()
		self._assert_drop_signature(root)
		if self._discover_sites(root):
			raise ValidationError("Cannot remove non-empty bench directory")
		root.revalidate()
		return root

	@staticmethod
	def _assert_drop_signature(root: SafePath) -> None:
		root.revalidate()
		if not is_bench_directory(root.path):
			raise ValidationError("Bench directory changed before removal")

	@property
	def conf(self):
		from bench.config.common_site_config import get_config

		return get_config(self.name)

	def init(self):
		self.setup.dirs()
		self.setup.env()
		self.setup.backups()

	def drop(self):
		root = self._validated_empty_drop_root()
		self.teardown.backups(root)
		self.teardown.dirs(root)

	def install(self, app, branch=None):
		from bench.app import App

		app = App(app, branch=branch, bench=self)
		with self.apps.mutation() as token:
			self.apps.add(app, token=token)
			self.apps.sync(token=token)

	def uninstall(self, app, no_backup=False, force=False):
		if app == "frappe":
			raise ValidationError("You cannot uninstall the app `frappe`")
		from bench.app import App

		with self.apps.mutation() as token:
			self.apps.validate_mutation_token(token=token)
			self.apps.initialize_apps(require_frappe=True)
			self.apps.validate_mutation_token(token=token)
			if not force:
				try:
					self.validate_app_uninstall(app)
				finally:
					self.apps.validate_mutation_token(token=token)
			try:
				self.apps.remove(
					App(app, bench=self, to_clone=False),
					no_backup=no_backup,
					token=token,
				)
			except InvalidRemoteException:
				if not force:
					raise

			self.apps.sync(token=token)
		# self.build() - removed because it seems unnecessary
		self.reload(_raise=False)

	@step(title="Building Bench Assets", success="Bench Assets Built")
	def build(self):
		# build assets & stuff
		run_frappe_cmd("build", bench_path=self.name)

	@step(title="Reloading Bench Processes", success="Bench Processes Reloaded")
	def reload(self, web=False, supervisor=True, systemd=True, _raise=True):
		"""If web is True, only web workers are restarted"""
		conf = self.conf

		if conf.get("developer_mode"):
			restart_process_manager(bench_path=self.name, web_workers=web)
		if supervisor or conf.get("restart_supervisor_on_update"):
			restart_supervisor_processes(bench_path=self.name, web_workers=web, _raise=_raise)
		if systemd and conf.get("restart_systemd_on_update"):
			restart_systemd_processes(bench_path=self.name, web_workers=web, _raise=_raise)

	def get_installed_apps(self) -> List:
		"""Returns list of installed apps on bench, not in excluded_apps.txt"""
		try:
			if use_uv():
				installed_packages = get_cmd_output(f"uv pip freeze --python {self.python}", cwd=self.name)
			else:
				installed_packages = get_cmd_output(f"{self.python} -m pip freeze", cwd=self.name)
		except Exception:
			installed_packages = []

		return [
			app
			for app in self.apps
			if app not in self.excluded_apps and app in installed_packages
		]


class BenchApps(MutableSequence):
	def __init__(self, bench: Bench):
		self.bench = bench
		root_argument = getattr(self.bench, "_root_argument", self.bench.name)
		self.repository = AppsStateRepository(root_argument)
		self.states_path = os.fspath(self.repository.states_path)
		self.apps_path = os.fspath(self.repository.apps_path)
		self.initialize_apps()
		self.set_states()

	def set_states(self, *, token: AppsStateMutationToken | None = None):
		states = self.repository.read_states(token=token)
		self._states_missing = states is None
		self.states = {} if states is None else states

	def mutation(self):
		"""Return the outer app-state mutation context for adapter ownership."""
		return self.repository.mutation()

	def validate_mutation_token(self, *, token: AppsStateMutationToken) -> None:
		self.repository.validate_token(token=token)

	def update_apps_states(
		self,
		app_dir: str = None,
		app_name: Union[str, None] = None,
		branch: Union[str, None] = None,
		required: List = UNSET_ARG,
		*,
		token: AppsStateMutationToken | None = None,
	):
		if token is None:
			with self.mutation() as owned_token:
				return self.update_apps_states(
					app_dir=app_dir,
					app_name=app_name,
					branch=branch,
					required=required,
					token=owned_token,
				)
		return self._sync_under_token(
			app_dir=app_dir,
			app_name=app_name,
			branch=branch,
			required=required,
			token=token,
		)

	def _update_states_data(
		self,
		*,
		app_dir: str = None,
		app_name: Union[str, None] = None,
		branch: Union[str, None] = None,
		required: List = UNSET_ARG,
	):
		if required == UNSET_ARG:
			required = []
		if app_name and app_name not in self.apps:
			if app_name == "frappe":
				self.apps.insert(0, app_name)
			else:
				self.apps.append(app_name)
		if self.apps and self._states_missing:
			# idx according to apps listed in apps.txt (backwards compatibility)
			# Keeping frappe as the first app.
			print("Found existing apps updating states...")
			for idx, app in enumerate(self.apps, start=1):
				self.states[app] = {
					"resolution": {"commit_hash": None, "branch": None},
					"required": required,
					"idx": idx,
					"version": get_current_version(app, self.bench.name),
				}

		apps_to_remove = []
		for app in self.states:
			if app not in self.apps:
				apps_to_remove.append(app)

		for app in apps_to_remove:
			del self.states[app]

		if app_name and not app_dir:
			app_dir = app_name

		if app_name and app_name not in self.states:
			version = get_current_version(app_name, self.bench.name)

			app_dir = os.path.join(self.apps_path, app_dir)
			is_repo = is_git_repo(app_dir)
			if is_repo:
				if not branch:
					branch = run_checked(
						["git", "rev-parse", "--abbrev-ref", "HEAD"],
						capture_output=True,
						cwd=app_dir,
					).stdout.rstrip()

				branch = _validated_git_branch(branch, cwd=app_dir)
				commit_result = run_checked(
					[
						"git",
						"rev-parse",
						"--verify",
						f"{branch}^{{commit}}",
					],
					capture_output=True,
					cwd=app_dir,
				)
				commit_hash = _parse_git_commit_id(commit_result.stdout)

			self.states[app_name] = {
				"is_repo": is_repo,
				"resolution": "not a repo"
				if not is_repo
				else {"commit_hash": commit_hash, "branch": branch},
				"required": required,
				"idx": len(self.states) + 1,
				"version": version,
			}

		for idx, app in enumerate(self.apps, start=1):
			if app not in self.states:
				self.states[app] = {
					"resolution": {"commit_hash": None, "branch": None},
					"required": required,
					"idx": idx,
					"version": get_current_version(app, self.bench.name),
				}

		ordered_names = []
		if "frappe" in self.states:
			ordered_names.append("frappe")
		ordered_names.extend(
			app
			for app in self.apps
			if app != "frappe" and app in self.states
		)
		ordered_names.extend(app for app in self.states if app not in ordered_names)
		ordered_states = {}
		for idx, app in enumerate(ordered_names, start=1):
			state = self.states[app]
			if isinstance(state, dict):
				state["idx"] = idx
			ordered_states[app] = state
		self.states = ordered_states

	def sync(
		self,
		app_name: Union[str, None] = None,
		app_dir: Union[str, None] = None,
		branch: Union[str, None] = None,
		required: List = UNSET_ARG,
		*,
		token: AppsStateMutationToken | None = None,
	):
		if token is None:
			with self.mutation() as owned_token:
				return self.sync(
					app_name=app_name,
					app_dir=app_dir,
					branch=branch,
					required=required,
					token=owned_token,
				)
		return self._sync_under_token(
			app_name=app_name,
			app_dir=app_dir,
			branch=branch,
			required=required,
			token=token,
		)

	def _sync_under_token(
		self,
		*,
		app_name: Union[str, None] = None,
		app_dir: Union[str, None] = None,
		branch: Union[str, None] = None,
		required: List = UNSET_ARG,
		token: AppsStateMutationToken,
	):
		self.validate_mutation_token(token=token)
		self.initialize_apps(require_frappe=True)
		self.validate_mutation_token(token=token)
		self.set_states(token=token)
		self.validate_mutation_token(token=token)
		self._update_states_data(
			app_name=app_name,
			app_dir=app_dir,
			branch=branch,
			required=required,
		)
		self.validate_mutation_token(token=token)
		self.repository.publish(self.apps, self.states, token=token)
		self._states_missing = False

	def initialize_apps(self, *, require_frappe: bool = False):
		try:
			apps = [
				x
				for x in os.listdir(self.apps_path)
				# Skip worktrees, as in upstream Bench.
				if "." not in x and is_frappe_app(os.path.join(self.apps_path, x))
			]
		except FileNotFoundError:
			self.apps = []
			return
		if not apps:
			self.apps = []
			return
		if "frappe" not in apps:
			self.apps = []
			if require_frappe:
				raise AppsStateInvariantError(
					"non-empty application tree does not contain frappe"
				)
			return
		apps.remove("frappe")
		apps.insert(0, "frappe")
		self.apps = apps

	def __getitem__(self, key):
		"""retrieves an item by its index, key"""
		return self.apps[key]

	def __setitem__(self, key, value):
		"""set the item at index, key, to value"""
		# should probably not be allowed
		# self.apps[key] = value
		raise NotImplementedError

	def __delitem__(self, key):
		"""removes the item at index, key"""
		# TODO: uninstall and delete app from bench
		del self.apps[key]

	def __len__(self):
		return len(self.apps)

	def insert(self, key, value):
		"""add an item, value, at index, key."""
		# TODO: fetch and install app to bench
		self.apps.insert(key, value)

	def add(self, app: "App", *, token: AppsStateMutationToken):
		self.validate_mutation_token(token=token)
		if getattr(app, "bench", None) is not self.bench:
			raise AppsStateTokenError(
				"application belongs to a different Bench instance"
			)
		try:
			app.get(token=token)
		finally:
			self.validate_mutation_token(token=token)
		try:
			app.install(token=token)
		finally:
			self.validate_mutation_token(token=token)
		if app.app_name not in self.apps:
			try:
				self.apps.append(app.app_name)
			finally:
				self.validate_mutation_token(token=token)
			try:
				self.apps.sort()
			finally:
				self.validate_mutation_token(token=token)

	def remove(
		self,
		app: "App",
		no_backup: bool = False,
		*,
		token: AppsStateMutationToken,
	):
		self.validate_mutation_token(token=token)
		if getattr(app, "bench", None) is not self.bench:
			raise AppsStateTokenError(
				"application belongs to a different Bench instance"
			)
		try:
			app.uninstall(token=token)
		finally:
			self.validate_mutation_token(token=token)
		try:
			app.remove(no_backup=no_backup, token=token)
		finally:
			self.validate_mutation_token(token=token)
		try:
			self.apps.remove(app.app_name)
		finally:
			self.validate_mutation_token(token=token)

	def append(self, app: "App"):
		with self.mutation() as token:
			self.add(app, token=token)
			self.sync(token=token)

	def __repr__(self):
		return self.__str__()

	def __str__(self):
		return str([x for x in self.apps])


class BenchSetup(Base):
	def __init__(self, bench: Bench):
		self.bench = bench
		self.cwd = self.bench.cwd

	@step(title="Setting Up Directories", success="Directories Set Up")
	def dirs(self):
		os.makedirs(self.bench.name, exist_ok=True)

		for dirname in paths_in_bench:
			os.makedirs(os.path.join(self.bench.name, dirname), exist_ok=True)

	@step(title="Setting Up Environment", success="Environment Set Up")
	def env(self, python="python3"):
		"""Setup env folder
		- create env if not exists
		- upgrade env pip
		- install frappe python dependencies
		"""
		import bench.cli
		import click

		verbose = bench.cli.verbose

		click.secho("Setting Up Environment", fg="yellow")

		frappe = os.path.join(self.bench.name, "apps", "frappe")
		quiet_flag = "" if verbose else "--quiet"

		if not os.path.exists(self.bench.python):
			if use_uv():
				if os.environ.get("FRAPPE_DOCKER_BUILD"):
					self.run(f"uv venv env --seed --link-mode=copy --python {python}", cwd=self.bench.name)
				else:
					self.run(f"uv venv env --seed --python {python}", cwd=self.bench.name)
			else:
				venv = get_venv_path(verbose=verbose, python=python)
				self.run(f"{venv} env", cwd=self.bench.name)
				self.pip()
				self.wheel()

		if os.path.exists(frappe):
				env = None

				from bench.utils.app import get_current_frappe_version
				if get_current_frappe_version(self.bench.name) >= 16:
					check_pkg_config()
					# macOS needs a custom PKG_CONFIG_DIR for frappe v16+
					if sys.platform == "darwin":
						env = {
							"PKG_CONFIG_PATH": get_mariadb_pkgconfig_path(),
						}

				if use_uv():
					self.run(
						f"uv pip install {quiet_flag} -e {frappe} --python {self.bench.python}",
						cwd=self.bench.name, env=env,
					)
				else:
					self.run(
						f"{self.bench.python} -m pip install {quiet_flag} --upgrade -e {frappe}",
						cwd=self.bench.name, env=env,
					)

	@step(title="Setting Up Bench Config", success="Bench Config Set Up")
	def config(self, redis=True, procfile=True, additional_config=None):
		"""Setup config folder
		- create pids folder
		- generate sites/common_site_config.json
		"""
		setup_config(self.bench.name, additional_config=additional_config)

		if redis:
			from bench.config.redis import generate_config

			generate_config(self.bench.name)

		if procfile:
			from bench.config.procfile import setup_procfile

			setup_procfile(self.bench.name, skip_redis=not redis)

	@step(title="Updating pip", success="Updated pip")
	def pip(self, verbose=False):
		"""Updates env pip; assumes that env is setup"""
		import bench.cli

		verbose = bench.cli.verbose or verbose
		quiet_flag = "" if verbose else "--quiet"

		if pip_version := os.environ.get("PIP_VERSION", ""):
			pip_version = f"=={pip_version}"

		if use_uv():
			return self.run(
				f"uv pip install {quiet_flag} --upgrade pip{pip_version} --python {self.bench.python}", cwd=self.bench.name
			)

		return self.run(
			f"{self.bench.python} -m pip install {quiet_flag} --upgrade pip{pip_version}", cwd=self.bench.name
		)

	@step(title="Installing wheel", success="Installed wheel")
	def wheel(self, verbose=False):
		"""Wheel is required for building old setup.py packages.
		ref: https://github.com/pypa/pip/issues/8559"""
		import bench.cli

		verbose = bench.cli.verbose or verbose
		quiet_flag = "" if verbose else "--quiet"

		if use_uv():
			return self.run(
				f"uv pip install {quiet_flag} wheel --python {self.bench.python}", cwd=self.bench.name
			)

		return self.run(
			f"{self.bench.python} -m pip install {quiet_flag} wheel", cwd=self.bench.name
		)

	def logging(self):
		from bench.utils import setup_logging

		return setup_logging(bench_path=self.bench.name)

	@step(title="Setting Up Bench Patches", success="Bench Patches Set Up")
	def patches(self):
		shutil.copy(
			os.path.join(os.path.dirname(os.path.abspath(__file__)), "patches", "patches.txt"),
			os.path.join(self.bench.name, "patches.txt"),
		)

	@step(title="Setting Up Backups Cronjob", success="Backups Cronjob Set Up")
	def backups(self):
		# TODO: to something better for logging data? - maybe a wrapper that auto-logs with more context
		logger.log("setting up backups")

		from crontab import CronTab

		bench_dir = os.path.abspath(self.bench.name)
		user = self.bench.conf.get("frappe_user")
		logfile = os.path.join(bench_dir, "logs", "backup.log")
		system_crontab = CronTab(user=user)
		backup_command = f"cd {bench_dir} && {sys.argv[0]} --verbose --site all backup"
		job_command = f"{backup_command} >> {logfile} 2>&1"

		if job_command not in str(system_crontab):
			job = system_crontab.new(
				command=job_command, comment="bench auto backups set for every 6 hours"
			)
			job.every(6).hours()
			system_crontab.write()

		logger.log("backups were set up")

	@job(title="Setting Up Bench Dependencies", success="Bench Dependencies Set Up")
	def requirements(self, apps=None):
		"""Install and upgrade specified / all installed apps on given Bench"""
		from bench.app import App

		apps = apps or self.bench.apps

		self.pip()

		print(f"Installing {len(apps)} applications...")

		for app in apps:
			path_to_app = os.path.join(self.bench.name, "apps", app)
			app = App(path_to_app, bench=self.bench, to_clone=False).install(
				skip_assets=True, restart_bench=False, ignore_resolution=True
			)

	def python(self, apps=None):
		"""Install and upgrade Python dependencies for specified / all installed apps on given Bench"""
		import bench.cli

		apps = apps or self.bench.apps

		quiet_flag = "" if bench.cli.verbose else "--quiet"

		self.pip()

		if not apps:
			return

		env = self._frappe_build_env() if "frappe" in apps else None
		app_paths = [os.path.join(self.bench.name, "apps", app) for app in apps]

		if use_uv():
			# Install all apps in one call, so that uv resolves their requirements
			# together and can build them in parallel.
			# Scope the upgrade to the apps themselves so uv doesn't eagerly bump shared
			# transitive deps that already satisfy other installed apps' constraints.
			# `uv pip install --upgrade` upgrades everything (eager), unlike pip's
			# default only-if-needed strategy. See frappe/bench#1683.
			log(f"\nInstalling python dependencies for {', '.join(apps)}", level=3, no_log=True)
			all_upgrade_flags = " ".join(
				f"--upgrade-package {get_app_name(self.bench.name, app)}" for app in apps
			)
			all_editable_flags = " ".join(f"-e {app_path}" for app_path in app_paths)
			return_code = self.run(
				f"uv pip install {quiet_flag} {all_upgrade_flags} {all_editable_flags} --python {self.bench.python}",
				env=env,
				_raise=False,
			)
			if not return_code:
				return

			# Requirements of different apps can conflict. Installing the apps one by
			# one still works in that case: the app installed last wins.
			log(
				"Could not install the python dependencies of all apps together."
				" Installing them one by one instead.",
				level=3,
			)

		for app, app_path in zip(apps, app_paths):
			app_env = env if app == "frappe" else None
			log(f"\nInstalling python dependencies for {app}", level=3, no_log=True)
			if use_uv():
				upgrade_package = get_app_name(self.bench.name, app)
				self.run(
					f"uv pip install {quiet_flag} --upgrade-package {upgrade_package} -e {app_path} --python {self.bench.python}",
					env=app_env,
				)
			else:
				self.run(f"{self.bench.python} -m pip install {quiet_flag} --upgrade -e {app_path}", env=app_env)

	def _frappe_build_env(self):
		from bench.utils.app import get_current_frappe_version

		if get_current_frappe_version(self.bench.name) >= 16:
			check_pkg_config()
		if sys.platform == "darwin":
			return {"PKG_CONFIG_PATH": get_mariadb_pkgconfig_path()}
		return None

	def node(self, apps=None):
		"""Install and upgrade Node dependencies for specified / all apps on given Bench"""
		from bench.utils.bench import update_node_packages

		return update_node_packages(bench_path=self.bench.name, apps=apps)


class BenchTearDown:
	def __init__(self, bench):
		self.bench = bench

	def backups(self, root: SafePath = None):
		root = root or self.bench._safe_root()
		root.revalidate()
		remove_backups_crontab(os.fspath(root.path))

	def dirs(self, root: SafePath = None):
		root = root or self.bench._validated_empty_drop_root()
		self.bench._assert_drop_signature(root)
		if self.bench._discover_sites(root):
			raise ValidationError("Cannot remove non-empty bench directory")
		root.revalidate()
		root.remove_tree()
