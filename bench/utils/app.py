# imports - standard imports
import ast
import os
import pathlib
import re
import stat
import subprocess
import sys
import warnings
from functools import lru_cache
from typing import List, Optional

from bench.app import get_repo_dir

# imports - module imports
from bench.exceptions import (
	AppInstallationError,
	DependencyAuthenticationError,
	DependencyHTTPError,
	DependencyParseError,
	DependencyTransportError,
	InvalidBranchException,
	InvalidRemoteException,
	VersionNotFound,
)
from bench.utils.process import ProcessExecutionError, run_checked
from bench.utils.paths import SafePath, UnsafePathError


_DISTRIBUTION_NAME = re.compile(
	r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$"
)


def _validated_git_branch(branch: str, *, cwd: str) -> str:
	if not isinstance(branch, str) or not branch:
		raise ValueError("Git branch name is invalid")
	if branch == "HEAD":
		return branch
	result = run_checked(
		["git", "check-ref-format", "--branch", branch],
		capture_output=True,
		cwd=cwd,
	)
	if result.stdout.splitlines() != [branch]:
		raise ValueError("Git branch name is invalid")
	return branch


def is_version_upgrade(app="frappe", bench_path=".", branch=None):
	upstream_version = get_upstream_version(app=app, branch=branch, bench_path=bench_path)

	if not upstream_version:
		raise InvalidBranchException(
			f"Specified branch of app {app} is not in upstream remote"
		)

	local_version = get_major_version(get_current_version(app, bench_path=bench_path))
	upstream_version = get_major_version(upstream_version)

	if upstream_version > local_version:
		return (True, local_version, upstream_version)

	return (False, local_version, upstream_version)


def switch_branch(branch, apps=None, bench_path=".", upgrade=False, check_upgrade=True):
	import git

	from bench.bench import Bench
	from bench.utils import exec_cmd, log
	from bench.utils.bench import (
		build_assets,
		patch_sites,
		post_upgrade,
	)
	from bench.utils.system import backup_all_sites

	apps_dir = os.path.join(bench_path, "apps")
	version_upgrade = (False,)
	switched_apps = []

	if not apps:
		apps = [
			name for name in os.listdir(apps_dir) if os.path.isdir(os.path.join(apps_dir, name))
		]

	for app in apps:
		app_dir = os.path.join(apps_dir, app)

		if not os.path.exists(app_dir):
			log(f"{app} does not exist!", level=2)
			continue

		repo = git.Repo(app_dir)
		unshallow_flag = os.path.exists(os.path.join(app_dir, ".git", "shallow"))
		log(f"Fetching upstream {'unshallow ' if unshallow_flag else ''}for {app}")

		exec_cmd("git remote set-branches upstream  '*'", cwd=app_dir)
		exec_cmd(
			f"git fetch --all{' --unshallow' if unshallow_flag else ''} --quiet", cwd=app_dir
		)

		if check_upgrade:
			version_upgrade = is_version_upgrade(app=app, bench_path=bench_path, branch=branch)
			if version_upgrade[0] and not upgrade:
				log(
					f"Switching to {branch} will cause upgrade from"
					f" {version_upgrade[1]} to {version_upgrade[2]}. Pass --upgrade to"
					" confirm",
					level=2,
				)
				sys.exit(1)

		print("Switching for " + app)
		exec_cmd(f"git checkout -f {branch}", cwd=app_dir)

		if str(repo.active_branch) == branch:
			switched_apps.append(app)
		else:
			log(f"Switching branches failed for: {app}", level=2)

	if switched_apps:
		log(f"Successfully switched branches for: {', '.join(switched_apps)}", level=1)
		print(
			"Please run `bench update --patch` to be safe from any differences in"
			" database schema"
		)

	if version_upgrade[0] and upgrade:
		Bench(bench_path).setup.requirements()
		backup_all_sites()
		patch_sites()
		build_assets()
		post_upgrade(version_upgrade[1], version_upgrade[2])


def switch_to_branch(branch=None, apps=None, bench_path=".", upgrade=False):
	switch_branch(branch, apps=apps, bench_path=bench_path, upgrade=upgrade)


def switch_to_develop(apps=None, bench_path=".", upgrade=True):
	switch_branch("develop", apps=apps, bench_path=bench_path, upgrade=upgrade)


def get_version_from_string(contents, field="__version__"):
	match = re.search(
		r"^(\s*%s\s*=\s*['\\\"])(.+?)(['\"])" % field, contents, flags=(re.S | re.M)
	)
	if not match:
		raise VersionNotFound(f"{contents} is not a valid version")
	return match.group(2)


def get_major_version(version):
	import semantic_version

	return semantic_version.Version(version).major


def get_develop_version(app, bench_path="."):
	repo_dir = get_repo_dir(app, bench_path=bench_path)
	with open(os.path.join(repo_dir, os.path.basename(repo_dir), "hooks.py")) as f:
		return get_version_from_string(f.read(), field="develop_version")


def get_upstream_version(app, branch=None, bench_path="."):
	repo_dir = get_repo_dir(app, bench_path=bench_path)
	if not branch:
		branch = get_current_branch(app, bench_path=bench_path)

	try:
		branch = _validated_git_branch(branch, cwd=repo_dir)
		run_checked(
			[
				"git",
				"fetch",
				"--depth=1",
				"--no-tags",
				"--",
				"upstream",
				branch,
			],
			cwd=repo_dir,
		)
	except (ProcessExecutionError, ValueError):
		raise InvalidRemoteException(
			f"Failed to fetch from remote named upstream for {app}"
		) from None

	try:
		contents = run_checked(
			[
				"git",
				"show",
				f"refs/remotes/upstream/{branch}:{app}/__init__.py",
			],
			capture_output=True,
			merge_stderr=True,
			cwd=repo_dir,
		).stdout
	except ProcessExecutionError as error:
		if "Invalid object" in (error.output or ""):
			return None
		raise
	return get_version_from_string(contents)


def get_current_frappe_version(bench_path="."):
	try:
		return get_major_version(get_current_version("frappe", bench_path=bench_path))
	except OSError:
		return 0


def get_current_branch(app, bench_path="."):
	from bench.utils import get_cmd_output

	repo_dir = get_repo_dir(app, bench_path=bench_path)
	return get_cmd_output("git symbolic-ref -q --short HEAD", cwd=repo_dir)


@lru_cache(maxsize=5)
def get_required_deps(org, name, branch, deps="hooks.py"):
	import base64
	import binascii

	import requests

	git_api_url = f"https://api.github.com/repos/{org}/{name}/contents/{name}/{deps}"
	params = {"ref": branch or "develop"}
	transport_failed = False
	try:
		response = requests.get(
			url=git_api_url,
			params=params,
			timeout=(5, 30),
		)
	except requests.RequestException:
		transport_failed = True
	if transport_failed:
		raise DependencyTransportError() from None

	status_code = response.status_code
	if (
		isinstance(status_code, bool)
		or not isinstance(status_code, int)
		or not 100 <= status_code <= 599
	):
		raise DependencyParseError() from None
	if status_code in (401, 403):
		raise DependencyAuthenticationError(status_code) from None
	if not 200 <= status_code < 300:
		raise DependencyHTTPError(status_code) from None

	parse_failed = False
	try:
		payload = response.json()
	except (TypeError, ValueError):
		parse_failed = True
	if parse_failed:
		raise DependencyParseError() from None

	try:
		if not isinstance(payload, dict) or payload.get("encoding") != "base64":
			raise ValueError
		encoded = payload["content"]
		if not isinstance(encoded, str):
			raise TypeError
		compact = "".join(encoded.split()).encode("ascii")
		contents = base64.b64decode(compact, validate=True).decode("utf-8")
	except (
		binascii.Error,
		KeyError,
		TypeError,
		UnicodeError,
		ValueError,
	):
		parse_failed = True
	if parse_failed:
		raise DependencyParseError() from None
	return contents


def required_apps_from_hooks(required_deps: str, local: bool = False) -> List:
	if local:
		read_failed = False
		decode_failed = False
		try:
			required_deps = pathlib.Path(required_deps).read_text(encoding="utf-8")
		except OSError:
			read_failed = True
		except UnicodeError:
			decode_failed = True
		if read_failed:
			raise DependencyTransportError() from None
		if decode_failed:
			raise DependencyParseError() from None
	if not isinstance(required_deps, str):
		raise DependencyParseError() from None

	parse_failed = False
	try:
		tree = ast.parse(required_deps)
	except (SyntaxError, TypeError, ValueError):
		parse_failed = True
	if parse_failed:
		raise DependencyParseError() from None

	values = []
	found_statements = set()
	try:
		for statement in tree.body:
			value_node = None
			if isinstance(statement, ast.Assign) and any(
				isinstance(target, ast.Name) and target.id == "required_apps"
				for target in statement.targets
			):
				value_node = statement.value
			elif (
				isinstance(statement, ast.AnnAssign)
				and isinstance(statement.target, ast.Name)
				and statement.target.id == "required_apps"
			):
				value_node = statement.value
			elif (
				isinstance(statement, ast.AugAssign)
				and isinstance(statement.target, ast.Name)
				and statement.target.id == "required_apps"
			):
				if not isinstance(statement.op, ast.Add):
					raise ValueError
				value_node = statement.value

			if value_node is None:
				continue
			found_statements.add(id(statement))
			literal = ast.literal_eval(value_node)
			if not isinstance(literal, (list, tuple)) or not all(
				isinstance(item, str) and item for item in literal
			):
				raise ValueError
			if isinstance(statement, (ast.Assign, ast.AnnAssign)):
				values = list(literal)
			else:
				values.extend(literal)

		for node in ast.walk(tree):
			if id(node) in found_statements:
				continue
			if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and any(
				isinstance(target, ast.Name) and target.id == "required_apps"
				for target in (
					node.targets
					if isinstance(node, ast.Assign)
					else (node.target,)
				)
			):
				raise ValueError
	except (TypeError, ValueError):
		parse_failed = True
	if parse_failed:
		raise DependencyParseError() from None
	return values


def get_remote(app, bench_path="."):
	repo_dir = get_repo_dir(app, bench_path=bench_path)
	contents = subprocess.check_output(
		["git", "remote", "-v"], cwd=repo_dir, stderr=subprocess.STDOUT
	)
	contents = contents.decode("utf-8")
	if re.findall(r"upstream[\s]+", contents):
		return "upstream"
	elif not contents:
		# if contents is an empty string => remote doesn't exist
		return False
	else:
		# get the first remote
		return contents.splitlines()[0].split()[0]


def get_app_name_from_setup(contents: str) -> str | None:
	"""Parse the ast to find the app name in setup.py"""
	tree = ast.parse(contents)
	for node in tree.body:
		if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
			call = node.value
			if getattr(call.func, "id", None) == "setup":
				for kwarg in call.keywords:
					if kwarg.arg == "name" and isinstance(kwarg.value, ast.Constant):
						return kwarg.value.value


def _validate_distribution_name(value) -> str:
	if not isinstance(value, str) or _DISTRIBUTION_NAME.fullmatch(value) is None:
		raise AppInstallationError("App package name is invalid")
	return value


def get_app_name(
	bench_path: str,
	folder_name: str,
	*,
	bench_apps=None,
	token=None,
) -> str:
	"""Retrieves `name` attribute of app - equivalent to distribution name
	of python package. Fetches from pyproject.toml, setup.cfg or setup.py
	whichever defines it in that order.
	"""
	if token is not None and bench_apps is None:
		raise TypeError("bench_apps is required when borrowing a mutation token")
	if bench_apps is None:
		from bench.bench import Bench

		bench_apps = Bench(bench_path).apps
	bound_name = os.fspath(bench_apps.bench.name)
	root_argument = getattr(
		bench_apps.bench, "_root_argument", os.path.abspath(bound_name)
	)
	root = SafePath.root_argument(root_argument)
	if os.fspath(bench_path) != bound_name:
		try:
			candidate = SafePath.root_argument(bench_path)
		except (OSError, UnsafePathError):
			raise ValueError(
				"bench_path must identify the supplied BenchApps"
			) from None
		if candidate.path != root.path:
			raise ValueError("bench_path must identify the supplied BenchApps")
	if token is None:
		with bench_apps.mutation() as owned_token:
			return get_app_name(
				bench_path,
				folder_name,
				bench_apps=bench_apps,
				token=owned_token,
			)
	bench_apps.validate_mutation_token(token=token)

	app_name = None
	apps_root = SafePath.child_component(root, "apps")
	if apps_root.identity is None or not stat.S_ISDIR(apps_root.identity.mode):
		raise ValueError(f"Bench apps path is not a directory: {apps_root.path}")
	source = SafePath.child_component(apps_root, folder_name)
	if source.identity is None or not stat.S_ISDIR(source.identity.mode):
		raise ValueError(f"App path is not a directory: {source.path}")

	config_py_path = os.path.join(source.path, "setup.cfg")
	setup_py_path = os.path.join(source.path, "setup.py")

	pyproject_path = os.path.join(source.path, "pyproject.toml")
	pyproject = get_pyproject(pyproject_path)
	if pyproject:
		app_name = pyproject.get("project", {}).get("name")

	if app_name is None and os.path.exists(config_py_path):
		from setuptools.config import read_configuration

		config = read_configuration(config_py_path)
		app_name = config.get("metadata", {}).get("name")

	if app_name is None:
		# retrieve app name from setup.py as fallback
		with open(setup_py_path, "rb") as f:
			warnings.warn(
			"setup.py is deprecated. Please migrate to pyproject.toml (PEP 621) for future releases.",
			DeprecationWarning,
		)
			app_name = get_app_name_from_setup(f.read().decode("utf-8"))

	if app_name is None:
		raise AppInstallationError(
			"Could not determine the package name. Checked pyproject.toml, setup.cfg, and setup.py."
		)
	app_name = _validate_distribution_name(app_name)

	if folder_name != app_name:
		destination = SafePath.child_component(
			apps_root,
			app_name,
			must_exist=False,
		)
		if destination.exists:
			raise FileExistsError(f"App destination already exists: {destination.path}")
		bench_apps.validate_mutation_token(token=token)
		source.revalidate()
		destination.revalidate()
		os.rename(source.path, destination.path)
		bench_apps.validate_mutation_token(token=token)
		return app_name

	return folder_name


def get_pyproject(pyproject_path: str) -> Optional[dict]:
	if not os.path.exists(pyproject_path):
		return None

	try:
		from tomli import load
	except ImportError:
		from tomllib import load

	with open(pyproject_path, "rb") as f:
		return load(f)


def check_existing_dir(bench_path, repo_name):
	root = SafePath.root_argument(bench_path)
	apps_root = SafePath.child_component(root, "apps")
	if apps_root.identity is None or not stat.S_ISDIR(apps_root.identity.mode):
		raise ValueError(f"Bench apps path is not a directory: {apps_root.path}")
	cloned_path = SafePath.child_component(
		apps_root,
		repo_name,
		must_exist=False,
		allow_leaf_symlink=True,
	)
	dir_already_exists = cloned_path.exists and (
		cloned_path.leaf_is_symlink
		or stat.S_ISDIR(cloned_path.identity.mode)
	)
	return dir_already_exists, os.fspath(cloned_path.path)


def get_current_version(app, bench_path="."):
	current_version = None
	repo_dir = get_repo_dir(app, bench_path=bench_path)
	pyproject_path = os.path.join(repo_dir, "pyproject.toml")
	config_path = os.path.join(repo_dir, "setup.cfg")
	init_path = os.path.join(repo_dir, os.path.basename(repo_dir), "__init__.py")
	setup_path = os.path.join(repo_dir, "setup.py")

	try:
		pyproject = get_pyproject(pyproject_path)
		if pyproject:
			current_version = pyproject.get("project", {}).get("version")

		if not current_version and os.path.exists(config_path):
			from setuptools.config import read_configuration

			config = read_configuration(config_path)
			current_version = config.get("metadata", {}).get("version")
		if not current_version:
			with open(init_path) as f:
				current_version = get_version_from_string(f.read())

	except (AttributeError, VersionNotFound):
		# backward compatibility
		with open(setup_path) as f:
			current_version = get_version_from_string(f.read(), field="version")

	return current_version
