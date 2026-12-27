# imports - standard imports
import errno
import hashlib
import math
import os
import stat
import time
import unicodedata
from pathlib import Path

# imports - third party imports
import click


class _UnsafeInitLockError(RuntimeError):
	"""Raised when an init transaction lock cannot be trusted."""


class _AmbiguousInitLockError(_UnsafeInitLockError):
	"""Raised when more than one persistent lock exists for one target."""


class _InitTargetLockTimeout(TimeoutError):
	"""Raised when another init transaction owns the target lock too long."""


class _UnsafeInitRollbackError(RuntimeError):
	"""Raised when an init-owned directory is not safe to remove."""


def _validate_windows_path_components(components):
	for component in components:
		if component.endswith((".", " ")):
			raise _UnsafeInitLockError(
				"Windows init target components must not have a trailing dot or space"
			)


def _is_windows_reparse_point(metadata):
	reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
	return bool(getattr(metadata, "st_file_attributes", 0) & reparse_flag)


def _canonical_init_target(path):
	if isinstance(path, bytes):
		raise TypeError("Bench path must be text or a path-like object")
	value = os.fspath(path)
	if not isinstance(value, str):
		raise TypeError("Bench path must resolve to text")
	if "\0" in value:
		raise ValueError("Bench path must not contain NUL")
	target = Path(os.path.abspath(value))
	if os.name == "nt":
		_validate_windows_path_components(target.parts[1:])
	return target


def _real_existing_ancestors(path):
	"""Return real existing directories from the filesystem root to ``path``."""
	path = Path(path)
	parts = path.parts
	if not path.is_absolute() or not parts:
		raise _UnsafeInitLockError("init lock requires an absolute target parent")

	current = Path(parts[0])
	directories = []
	for component in (None, *parts[1:]):
		if component is not None:
			current /= component
		try:
			metadata = current.lstat()
		except FileNotFoundError:
			break
		if stat.S_ISLNK(metadata.st_mode) or (
			os.name == "nt" and _is_windows_reparse_point(metadata)
		):
			from bench.utils.paths import SymlinkPathError

			raise SymlinkPathError(f"symlink path component is not allowed: {current}")
		if not stat.S_ISDIR(metadata.st_mode):
			raise _UnsafeInitLockError(
				"init target has a non-directory ancestor"
			)
		directories.append(current)

	if not directories:
		raise _UnsafeInitLockError("init target has no real existing ancestor")
	return directories


class _InitTargetLock:
	"""Persistent parent-side advisory lock for one canonical init target."""

	_POLL_INTERVAL = 0.05

	def __init__(self, target, *, timeout=10.0):
		if os.name not in {"posix", "nt"}:
			raise NotImplementedError(f"init locking is unsupported on {os.name}")
		if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
			raise TypeError("init lock timeout must be a number")
		self.timeout = float(timeout)
		if not math.isfinite(self.timeout) or self.timeout < 0:
			raise ValueError("init lock timeout must be finite and non-negative")

		self.target_path = _canonical_init_target(target)
		digest_key = unicodedata.normalize(
			"NFC", os.path.realpath(self.target_path)
		).casefold()
		digest_input = digest_key.encode(
			"utf-8", errors="surrogateescape"
		)
		self.digest = hashlib.sha256(digest_input).hexdigest()
		self.lock_name = f".bench-init-{self.digest}.lock"
		self.lock_path = self._select_lock_path()
		self._directory_identity = self._directory_snapshot(self.lock_path.parent)
		self._file_descriptor = None

	@staticmethod
	def _directory_snapshot(path):
		metadata = path.lstat()
		if (
			stat.S_ISLNK(metadata.st_mode)
			or (os.name == "nt" and _is_windows_reparse_point(metadata))
			or not stat.S_ISDIR(metadata.st_mode)
		):
			raise _UnsafeInitLockError("init lock parent must be a real directory")
		return metadata.st_dev, metadata.st_ino

	@staticmethod
	def _validate_lock_leaf(path):
		try:
			metadata = path.lstat()
		except FileNotFoundError:
			return None
		if (
			stat.S_ISLNK(metadata.st_mode)
			or (os.name == "nt" and _is_windows_reparse_point(metadata))
			or not stat.S_ISREG(metadata.st_mode)
		):
			raise _UnsafeInitLockError(
				"init transaction lock must be a stable regular file"
			)
		return metadata

	def _existing_lock_paths(self):
		paths = []
		for directory in _real_existing_ancestors(self.target_path.parent):
			lock_path = directory / self.lock_name
			if self._validate_lock_leaf(lock_path) is not None:
				paths.append(lock_path)
		return paths

	def _select_lock_path(self):
		directories = _real_existing_ancestors(self.target_path.parent)
		existing = []
		for directory in directories:
			lock_path = directory / self.lock_name
			if self._validate_lock_leaf(lock_path) is not None:
				existing.append(lock_path)
		if len(existing) > 1:
			raise _AmbiguousInitLockError(
				"multiple persistent init transaction locks exist for one target"
			)
		return existing[0] if existing else directories[-1] / self.lock_name

	def _open_lock_file(self):
		existing_ancestors = _real_existing_ancestors(self.lock_path.parent)
		if existing_ancestors[-1] != self.lock_path.parent:
			raise _UnsafeInitLockError("init lock parent is no longer reachable")
		if self._directory_snapshot(self.lock_path.parent) != self._directory_identity:
			raise _UnsafeInitLockError("init lock parent identity changed")
		self._validate_lock_leaf(self.lock_path)

		flags = os.O_RDWR | os.O_CREAT
		flags |= getattr(os, "O_CLOEXEC", 0)
		flags |= getattr(os, "O_NOFOLLOW", 0)
		try:
			file_descriptor = os.open(self.lock_path, flags, 0o600)
		except OSError as error:
			if error.errno == errno.ELOOP:
				raise _UnsafeInitLockError(
					"init transaction lock must be a stable regular file"
				) from error
			raise

		try:
			descriptor_metadata = os.fstat(file_descriptor)
			path_metadata = self.lock_path.lstat()
			if (
				stat.S_ISLNK(path_metadata.st_mode)
				or not stat.S_ISREG(path_metadata.st_mode)
				or not stat.S_ISREG(descriptor_metadata.st_mode)
				or (descriptor_metadata.st_dev, descriptor_metadata.st_ino)
				!= (path_metadata.st_dev, path_metadata.st_ino)
				or self._directory_snapshot(self.lock_path.parent)
				!= self._directory_identity
			):
				raise _UnsafeInitLockError(
					"init transaction lock identity changed while opening"
				)
			existing = self._existing_lock_paths()
			if existing != [self.lock_path]:
				raise _AmbiguousInitLockError(
					"multiple persistent init transaction locks exist for one target"
				)
		except BaseException:
			os.close(file_descriptor)
			raise
		return file_descriptor

	@staticmethod
	def _try_acquire(file_descriptor):
		try:
			if os.name == "posix":
				import fcntl

				fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
			else:
				import msvcrt

				if os.fstat(file_descriptor).st_size == 0:
					os.write(file_descriptor, b"\0")
				os.lseek(file_descriptor, 0, os.SEEK_SET)
				msvcrt.locking(file_descriptor, msvcrt.LK_NBLCK, 1)
		except OSError as error:
			if error.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
				return False
			raise
		return True

	def acquire(self):
		if self._file_descriptor is not None:
			raise RuntimeError("init transaction lock is not reentrant")
		file_descriptor = self._open_lock_file()
		deadline = time.monotonic() + self.timeout
		try:
			while not self._try_acquire(file_descriptor):
				remaining = deadline - time.monotonic()
				if remaining <= 0:
					raise _InitTargetLockTimeout(
						f"timed out waiting for init transaction lock {self.digest}"
					)
				time.sleep(min(self._POLL_INTERVAL, remaining))
		except BaseException:
			os.close(file_descriptor)
			raise
		self._file_descriptor = file_descriptor
		try:
			self.revalidate()
		except BaseException:
			self._file_descriptor = None
			os.close(file_descriptor)
			raise
		return self

	def revalidate(self):
		if self._file_descriptor is None:
			raise RuntimeError("init transaction lock is not acquired")
		existing_ancestors = _real_existing_ancestors(self.lock_path.parent)
		if existing_ancestors[-1] != self.lock_path.parent:
			raise _UnsafeInitLockError("init lock parent is no longer reachable")
		if self._directory_snapshot(self.lock_path.parent) != self._directory_identity:
			raise _UnsafeInitLockError("init lock parent identity changed")

		path_metadata = self._validate_lock_leaf(self.lock_path)
		descriptor_metadata = os.fstat(self._file_descriptor)
		if (
			path_metadata is None
			or not stat.S_ISREG(descriptor_metadata.st_mode)
			or (descriptor_metadata.st_dev, descriptor_metadata.st_ino)
			!= (path_metadata.st_dev, path_metadata.st_ino)
		):
			raise _UnsafeInitLockError("init transaction lock identity changed")
		if self._existing_lock_paths() != [self.lock_path]:
			raise _AmbiguousInitLockError(
				"multiple persistent init transaction locks exist for one target"
			)

	def release(self):
		if self._file_descriptor is None:
			raise RuntimeError("init transaction lock is not acquired")
		file_descriptor = self._file_descriptor
		self._file_descriptor = None
		try:
			if os.name == "posix":
				import fcntl

				fcntl.flock(file_descriptor, fcntl.LOCK_UN)
			else:
				import msvcrt

				os.lseek(file_descriptor, 0, os.SEEK_SET)
				msvcrt.locking(file_descriptor, msvcrt.LK_UNLCK, 1)
		finally:
			os.close(file_descriptor)

	def __enter__(self):
		return self.acquire()

	def __exit__(self, exc_type, exc_value, traceback):
		self.release()


def _rmdir_owned_empty(safe_path):
	"""Remove an init-owned directory only while it is empty and unchanged."""
	safe_path.revalidate()
	identity = safe_path.identity
	if identity is None or not stat.S_ISDIR(identity.mode):
		raise _UnsafeInitRollbackError(
			f"rollback path is not an owned directory: {safe_path.path}"
		)

	metadata = safe_path.path.lstat()
	if (
		stat.S_ISLNK(metadata.st_mode)
		or (os.name == "nt" and _is_windows_reparse_point(metadata))
		or not stat.S_ISDIR(metadata.st_mode)
		or not identity.matches(metadata)
	):
		raise _UnsafeInitRollbackError(
			f"owned directory identity changed before rollback: {safe_path.path}"
		)

	with os.scandir(safe_path.path) as entries:
		if next(entries, None) is not None:
			raise _UnsafeInitRollbackError(
				f"owned directory is not empty: {safe_path.path}"
			)

	# Recheck after observing emptiness so a replacement cannot inherit ownership.
	metadata = safe_path.path.lstat()
	if (
		stat.S_ISLNK(metadata.st_mode)
		or (os.name == "nt" and _is_windows_reparse_point(metadata))
		or not stat.S_ISDIR(metadata.st_mode)
		or not identity.matches(metadata)
	):
		raise _UnsafeInitRollbackError(
			f"owned directory identity changed before removal: {safe_path.path}"
		)

	os.rmdir(safe_path.path)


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
@click.option(
	"--rollback/--no-rollback",
	default=None,
	help="Remove only empty directories created by this init on failure. Asks if not set.",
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
	rollback=None,
):
	from bench.utils import log
	from bench.utils.paths import SafePath
	from bench.utils.system import init

	with _InitTargetLock(path) as transaction_lock:
		target_path = transaction_lock.target_path
		root_existed_before = False
		created_parent_directories = []
		target = None
		created_root = None
		state_changed = False
		initialization_entered = False

		try:
			# The transaction lock must be held before this first existence check.
			transaction_lock.revalidate()
			root_existed_before = os.path.lexists(target_path)

			if not ignore_exist and root_existed_before:
				log(f"Bench instance already exists at {path}", level=2)
				return

			if not root_existed_before:
				missing_parents = []
				parent = target_path.parent
				while not os.path.lexists(parent):
					missing_parents.append(parent)
					if parent.parent == parent:
						raise FileNotFoundError(
							f"No existing parent for Bench path: {target_path}"
						)
					parent = parent.parent

				for missing_parent in reversed(missing_parents):
					parent_target = SafePath.root_argument(
						missing_parent, must_exist=False
					)
					parent_target.revalidate()
					transaction_lock.revalidate()
					os.mkdir(parent_target.path)
					state_changed = True
					created_parent_directories.append(
						SafePath.root_argument(parent_target.path)
					)

			target = SafePath.root_argument(
				target_path, must_exist=root_existed_before
			)
			if not root_existed_before:
				# Exclusive mkdir plus the retained inode proves root ownership.
				target.revalidate()
				transaction_lock.revalidate()
				os.mkdir(target.path)
				state_changed = True
				target = SafePath.root_argument(target.path)
				created_root = target

			transaction_lock.revalidate()
			initialization_entered = True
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
			transaction_lock.revalidate()
			log(f"Bench {path} initialized", level=1)
		except (Exception, SystemExit) as initialization_error:
			from bench.utils import get_traceback

			# Validation failures before any owned mutation need no rollback prompt.
			if not state_changed and not initialization_entered:
				raise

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

			# Prevent traceback output from overlapping the rollback prompt.
			time.sleep(1)
			print(get_traceback())

			log(f"There was a problem while creating {target_path}", level=2)
			confirmation_failed = False
			try:
				rollback_requested = rollback
				if rollback_requested is None:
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
				rollback_lock_valid = True
				try:
					transaction_lock.revalidate()
				except Exception as rollback_error:
					rollback_lock_valid = False
					record_rollback_note(
						initialization_error,
						f"Rollback incomplete because the transaction lock changed: {rollback_error}",
					)
					log(
						f'Rollback incomplete: preserving partial state at "{target_path}" because the transaction lock changed.',
						level=2,
					)

				if not rollback_lock_valid:
					pass
				elif root_existed_before and initialization_entered:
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
					removed_entries = 0
					rollback_incomplete = False
					can_remove_parents = True
					if created_root is not None:
						try:
							transaction_lock.revalidate()
							log(
								f'Checking newly created Bench directory "{created_root.path}" for safe rollback'
							)
							_rmdir_owned_empty(created_root)
							removed_entries += 1
						except Exception as rollback_error:
							can_remove_parents = False
							rollback_incomplete = True
							record_rollback_note(
								initialization_error,
								f"Rollback incomplete; partial state was preserved: {rollback_error}",
							)

					if can_remove_parents:
						for parent_target in reversed(created_parent_directories):
							try:
								transaction_lock.revalidate()
								_rmdir_owned_empty(parent_target)
								removed_entries += 1
							except Exception as rollback_error:
								rollback_incomplete = True
								record_rollback_note(
									initialization_error,
									f"Rollback incomplete; partial state was preserved: {rollback_error}",
								)
								break

					if state_changed and removed_entries == 0 and not rollback_incomplete:
						rollback_incomplete = True
						record_rollback_note(
							initialization_error,
							"Rollback incomplete; an owned setup entry could not be revalidated.",
						)
					if removed_entries:
						entry_label = "entry" if removed_entries == 1 else "entries"
						log(
							f"Removed {removed_entries} {entry_label} created by this init"
						)
					if rollback_incomplete:
						log(
							f'Rollback incomplete: preserving remaining partial state near "{target_path}".',
							level=2,
						)
			else:
				if confirmation_failed:
					log(
						f'Rollback was not confirmed: preserving partial state at "{target_path}".',
						level=2,
					)
				else:
					record_rollback_note(
						initialization_error,
						"Rollback was declined; partial initialization state was preserved.",
					)
					log(
						f'Rollback declined: preserving partial state at "{target_path}".',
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
@click.option(
	"--overwrite",
	is_flag=True,
	default=False,
	help="Overwrite and reinstall apps that already exist, without a prompt",
)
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
