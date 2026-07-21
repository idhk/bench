# imports - third party imports
import click


@click.command("init", help="Initialize a new bench instance in the specified path")
@click.argument("path")
@click.option(
	"--version",
	"--frappe-branch",
	"frappe_branch",
	default=None,
	help="Clone a particular branch of frappe",
)
@click.option(
	"--ignore-exist", is_flag=True, default=False, help="Ignore if Bench instance exists."
)
@click.option(
	"--python", type=str, default="python3", help="Path to Python Executable."
)
@click.option(
	"--apps_path", default=None, help="path to json files with apps to install after init"
)
@click.option("--frappe-path", default=None, help="path to frappe repo")
@click.option("--clone-from", default=None, help="copy repos from path")
@click.option(
	"--clone-without-update", is_flag=True, help="copy repos from path without update"
)
@click.option("--no-procfile", is_flag=True, help="Do not create a Procfile")
@click.option(
	"--no-backups",
	is_flag=True,
	help="Do not set up automatic periodic backups for all sites on this bench",
)
@click.option(
	"--skip-redis-config-generation",
	is_flag=True,
	help="Skip redis config generation if already specifying the common-site-config file",
)
@click.option("--skip-assets", is_flag=True, default=False, help="Do not build assets")
@click.option("--install-app", help="Install particular app after initialization")
@click.option("--verbose", is_flag=True, help="Verbose output during install")
@click.option(
	"--dev",
	is_flag=True,
	default=False,
	help="Enable developer mode and install development dependencies.",
)
def init(
	path,
	apps_path,
	frappe_path,
	frappe_branch,
	no_procfile,
	no_backups,
	clone_from,
	verbose,
	skip_redis_config_generation,
	clone_without_update,
	ignore_exist=False,
	skip_assets=False,
	python="python3",
	install_app=None,
	dev=False,
):
	import os

	from bench.utils import log
	from bench.utils.paths import SafePath
	from bench.utils.system import init

	root_existed_before = os.path.lexists(path)

	if not ignore_exist and root_existed_before:
		log(f"Bench instance already exists at {path}", level=2)
		return

	created_parent_directories = []
	if not root_existed_before:
		missing_parents = []
		parent = os.path.dirname(os.path.abspath(path))
		while not os.path.lexists(parent):
			missing_parents.append(parent)
			next_parent = os.path.dirname(parent)
			if next_parent == parent:
				raise FileNotFoundError(f"No existing parent for Bench path: {path}")
			parent = next_parent

		for missing_parent in reversed(missing_parents):
			parent_target = SafePath.root_argument(missing_parent, must_exist=False)
			parent_target.revalidate()
			os.mkdir(parent_target.path)
			created_parent_directories.append(
				SafePath.root_argument(parent_target.path)
			)

	target = SafePath.root_argument(path, must_exist=root_existed_before)
	if not root_existed_before:
		# An exclusive mkdir makes the root identity attributable to this init.
		# BenchSetup.dirs() retains its normal exist_ok behavior afterwards.
		target.revalidate()
		os.mkdir(target.path)
		target = SafePath.root_argument(target.path)

	try:
		init(
			os.fspath(target.path),
			apps_path=apps_path,  # can be used from --config flag? Maybe config file could have more info?
			no_procfile=no_procfile,
			no_backups=no_backups,
			frappe_path=frappe_path,
			frappe_branch=frappe_branch,
			install_app=install_app,
			clone_from=clone_from,
			skip_redis_config_generation=skip_redis_config_generation,
			clone_without_update=clone_without_update,
			skip_assets=skip_assets,
			python=python,
			verbose=verbose,
			dev=dev,
		)
		log(f"Bench {path} initialized", level=1)
	except (Exception, SystemExit) as initialization_error:
		import time

		from bench.utils import get_traceback

		def record_rollback_note(error, message):
			if add_note := getattr(error, "add_note", None):
				add_note(message)
			else:  # Python 3.10 has no BaseException.add_note().
				log(message, level=2)

		if isinstance(initialization_error, SystemExit) and (
			initialization_error.code is None or initialization_error.code == 0
		):
			initialization_error.code = 1
			record_rollback_note(
				initialization_error,
				"Initialization exited before completion; normalized to exit code 1.",
			)

		# add a sleep here so that the traceback of other processes doesnt overlap with the prompts
		time.sleep(1)
		print(get_traceback())

		log(f"There was a problem while creating {target.path}", level=2)
		confirmation_failed = False
		try:
			rollback_requested = click.confirm(
				"Do you want to rollback the changes that can be safely attributed to this init?"
			)
		except Exception as confirmation_error:
			record_rollback_note(
				initialization_error,
				f"Rollback confirmation failed; partial state was preserved: {confirmation_error}",
			)
			rollback_requested = False
			confirmation_failed = True

		if rollback_requested:
			if root_existed_before:
				try:
					target.revalidate()
				except Exception as rollback_error:
					record_rollback_note(
						initialization_error,
						f"Rollback incomplete because the pre-existing target identity changed: {rollback_error}",
					)
				record_rollback_note(
					initialization_error,
					"Rollback incomplete: the pre-existing Bench root and unjournaled entries were preserved.",
				)
				log(
					f'Rollback incomplete: preserving pre-existing Bench directory "{target.path}" '
					"and all contents; no new entries can be safely attributed without a journal.",
					level=2,
				)
			else:
				try:
					log(f'Removing newly created Bench directory "{target.path}"')
					target.remove_tree()
					for parent_target in reversed(created_parent_directories):
						parent_target.revalidate()
						os.rmdir(parent_target.path)
					if created_parent_directories:
						log(
							f"Removed {len(created_parent_directories)} newly created parent directories"
						)
				except Exception as rollback_error:
					record_rollback_note(
						initialization_error,
						f"Rollback incomplete; partial state was preserved: {rollback_error}",
					)
					log(
						f'Rollback incomplete: preserving remaining partial state near "{target.path}".',
						level=2,
					)
		else:
			if confirmation_failed:
				log(
					f'Rollback was not confirmed: preserving partial state at "{target.path}".',
					level=2,
				)
			else:
				record_rollback_note(
					initialization_error,
					"Rollback was declined; partial initialization state was preserved.",
				)
				log(
					f'Rollback declined: preserving partial state at "{target.path}".',
					level=2,
				)

		raise


@click.command("drop")
@click.argument("path")
def drop(path):
	from bench.bench import Bench
	from bench.exceptions import BenchNotFoundError, ValidationError

	bench = Bench(path)

	if not bench.exists:
		raise BenchNotFoundError(f"Bench {bench.name} does not exist")

	if bench.sites:
		raise ValidationError("Cannot remove non-empty bench directory")

	bench.drop()

	print("Bench dropped")


@click.command(
	["get", "get-app"],
	help="Clone an app from the internet or filesystem and set it up in your bench",
)
@click.argument("name", nargs=-1)  # Dummy argument for backward compatibility
@click.argument("git-url")
@click.option("--branch", default=None, help="branch to checkout")
@click.option("--overwrite", is_flag=True, default=False)
@click.option("--skip-assets", is_flag=True, default=False, help="Do not build assets")
@click.option(
	"--soft-link",
	is_flag=True,
	default=False,
	help="Create a soft link to git repo instead of clone.",
)
@click.option(
	"--init-bench", is_flag=True, default=False, help="Initialize Bench if not in one"
)
@click.option(
	"--resolve-deps",
	is_flag=True,
	default=False,
	help="Resolve dependencies before installing app",
)
@click.option(
	"--cache-key",
	type=str,
	default=None,
	help="Caches get-app artifacts if provided (only first 10 chars is used)",
)
@click.option(
	"--compress-artifacts",
	is_flag=True,
	default=False,
	help="Whether to gzip get-app artifacts that are to be cached",
)
def get_app(
	git_url,
	branch,
	name=None,
	overwrite=False,
	skip_assets=False,
	soft_link=False,
	init_bench=False,
	resolve_deps=False,
	cache_key=None,
	compress_artifacts=False,
):
	"clone an app from the internet and set it up in your bench"
	from bench.app import get_app

	get_app(
		git_url,
		branch=branch,
		skip_assets=skip_assets,
		overwrite=overwrite,
		soft_link=soft_link,
		init_bench=init_bench,
		resolve_deps=resolve_deps,
		cache_key=cache_key,
		compress_artifacts=compress_artifacts,
	)


@click.command("new-app", help="Create a new Frappe application under apps folder")
@click.option(
	"--no-git",
	is_flag=True,
	flag_value="--no-git",
	help="Do not initialize git repository for the app (available in Frappe v14+)",
)
@click.argument("app-name")
def new_app(app_name, no_git=None):
	from bench.app import new_app

	new_app(app_name, no_git)


@click.command(
	["remove", "rm", "remove-app"],
	help=(
		"Completely remove app from bench and re-build assets if not installed on any site"
	),
)
@click.option("--no-backup", is_flag=True, help="Do not backup app before removing")
@click.option("--force", is_flag=True, help="Force remove app")
@click.argument("app-name")
def remove_app(app_name, no_backup=False, force=False):
	from bench.bench import Bench

	bench = Bench(".")
	bench.uninstall(app_name, no_backup=no_backup, force=force)


@click.command("exclude-app", help="Exclude app from updating")
@click.argument("app_name")
def exclude_app_for_update(app_name):
	from bench.app import add_to_excluded_apps_txt

	add_to_excluded_apps_txt(app_name)


@click.command("include-app", help="Include app for updating")
@click.argument("app_name")
def include_app_for_update(app_name):
	"Include app from updating"
	from bench.app import remove_from_excluded_apps_txt

	remove_from_excluded_apps_txt(app_name)


@click.command(
	"pip",
	context_settings={"ignore_unknown_options": True, "help_option_names": []},
	help="For pip help use `bench pip help [COMMAND]` or `bench pip [COMMAND] -h`",
)
@click.argument("args", nargs=-1)
@click.pass_context
def pip(ctx, args):
	"Run pip commands in bench env"
	import os
	import shutil

	from bench.utils import use_uv
	from bench.utils.bench import get_env_cmd

	env_py = get_env_cmd("python")
	if use_uv() and (env_uv := shutil.which("uv")):
		os.execv(env_uv, (env_uv, "pip") + args + ("--python", env_py))
	else:
		os.execv(env_py, (env_py, "-m", "pip") + args)


@click.command(
	"validate-dependencies",
	help="Validates that all requirements specified in frappe-dependencies are met curently.",
)
@click.pass_context
def validate_dependencies(ctx):
	"Validate all specified frappe-dependencies."
	from bench.bench import Bench
	from bench.app import App

	bench = Bench(".")

	for app_name in bench.apps:
		app = App(app_name, bench=bench)
		app.validate_app_dependencies(throw=True)
