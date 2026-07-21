"""Coherent publication for the Bench application manifests.

Writers use one per-Bench lease and a durable pending generation so the next
lease owner can finish an interrupted two-file publication.  Readers that do
not participate in this lock remain a compatibility boundary: two independent
opens can span a generation switch even though each individual file is always
complete.

Directory durability is best-effort on platforms that report ``EINVAL`` or
``ENOTSUP`` for directory fsync.  That weaker platform branch is intentionally
not exercised by this module's tests.
"""

import errno
import hashlib
import json
import math
import os
import stat
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from bench.utils.files import (
	BenchFileLock,
	UnsafeFileTargetError,
	atomic_write_text,
	fsync_directory,
)
from bench.utils.paths import SafePath, UnsafePathError


_LOCK_NAME = ".apps-state.lock"
_PENDING_NAME = ".apps-state.pending.json"
_PENDING_VERSION = 1
_MISSING = object()


class BenchStateError(RuntimeError):
	"""Base class for unavailable or invalid Bench state."""


class AppsStateReadError(BenchStateError):
	"""Raised when a state file cannot be read reliably."""


class AppsStateCorruptError(BenchStateError):
	"""Raised when a present state or recovery file is malformed."""


class AppsStateInvariantError(BenchStateError):
	"""Raised when the application tree cannot describe a valid Bench."""


class AppsStateTokenError(BenchStateError):
	"""Raised when a mutation token is used outside its owning lease."""


class AppsStateWriteError(BenchStateError):
	"""Raised when no part of a requested generation was committed."""


class AppsStateCommitUnknownError(BenchStateError):
	"""Raised when recovery cannot determine or finish the requested commit."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AppsStateMutationToken:
	"""Unforgeable-by-identity lease proof passed to nested mutation adapters."""

	bench_path: Path
	owner_pid: int
	owner_thread_id: int
	lease_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _TargetPayload:
	payload: str
	sha256: str


@dataclass(frozen=True, slots=True)
class _PendingGeneration:
	generation: str
	targets: Mapping[str, _TargetPayload]


def _sha256(payload: str) -> str:
	return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_regular_text(path: Path, *, missing_ok: bool):
	flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
	flags |= getattr(os, "O_NOFOLLOW", 0)
	try:
		file_descriptor = os.open(path, flags)
	except FileNotFoundError:
		if missing_ok:
			return _MISSING
		raise AppsStateReadError(f"required state file is missing: {path}") from None
	except OSError as error:
		if error.errno == errno.ELOOP:
			raise AppsStateCorruptError(
				f"state path must not be a symlink: {path}"
			) from None
		raise AppsStateReadError(f"unable to read state file: {path}") from error

	try:
		descriptor_metadata = os.fstat(file_descriptor)
		if not stat.S_ISREG(descriptor_metadata.st_mode):
			raise AppsStateCorruptError(
				f"state path must be a regular file: {path}"
			)
		with os.fdopen(file_descriptor, "rb") as handle:
			file_descriptor = -1
			payload = handle.read()
		try:
			path_metadata = path.lstat()
		except FileNotFoundError:
			raise AppsStateReadError(
				f"state file changed while it was read: {path}"
			) from None
		if (
			stat.S_ISLNK(path_metadata.st_mode)
			or not stat.S_ISREG(path_metadata.st_mode)
			or (path_metadata.st_dev, path_metadata.st_ino)
			!= (descriptor_metadata.st_dev, descriptor_metadata.st_ino)
		):
			raise AppsStateReadError(
				f"state file changed while it was read: {path}"
			)
		try:
			return payload.decode("utf-8")
		except UnicodeDecodeError as error:
			raise AppsStateCorruptError(
				f"state file is not valid UTF-8: {path}"
			) from error
	finally:
		if file_descriptor >= 0:
			os.close(file_descriptor)


def _serialize_pending(record: _PendingGeneration) -> str:
	return json.dumps(
		{
			"version": _PENDING_VERSION,
			"generation": record.generation,
			"targets": {
				name: {"payload": target.payload, "sha256": target.sha256}
				for name, target in record.targets.items()
			},
		},
		indent=2,
		sort_keys=True,
	)


def _parse_pending(payload: str, path: Path) -> _PendingGeneration:
	if not payload:
		raise AppsStateCorruptError(f"pending generation is empty: {path}")
	try:
		value = json.loads(payload)
	except (TypeError, ValueError) as error:
		raise AppsStateCorruptError(
			f"pending generation is invalid JSON: {path}"
		) from error
	if not isinstance(value, dict) or value.get("version") != _PENDING_VERSION:
		raise AppsStateCorruptError(
			f"pending generation has an unsupported schema: {path}"
		)
	generation = value.get("generation")
	target_values = value.get("targets")
	if not isinstance(generation, str) or not generation:
		raise AppsStateCorruptError(
			f"pending generation has no valid identifier: {path}"
		)
	if not isinstance(target_values, dict) or set(target_values) != {
		"apps.txt",
		"apps.json",
	}:
		raise AppsStateCorruptError(
			f"pending generation has an invalid target set: {path}"
		)

	targets = {}
	for name, target_value in target_values.items():
		if not isinstance(target_value, dict):
			raise AppsStateCorruptError(
				f"pending generation target is malformed: {path}"
			)
		target_payload = target_value.get("payload")
		target_checksum = target_value.get("sha256")
		if (
			not isinstance(target_payload, str)
			or not isinstance(target_checksum, str)
			or _sha256(target_payload) != target_checksum
		):
			raise AppsStateCorruptError(
				f"pending generation checksum is invalid: {path}"
			)
		targets[name] = _TargetPayload(target_payload, target_checksum)

	apps_payload = targets["apps.txt"].payload
	app_names = [] if apps_payload == "" else apps_payload.split("\n")
	if not all(
		app_name and "\r" not in app_name and "\n" not in app_name
		for app_name in app_names
	):
		raise AppsStateCorruptError(
			f"pending apps.txt membership is malformed: {path}"
		)
	if len(set(app_names)) != len(app_names):
		raise AppsStateCorruptError(
			f"pending apps.txt contains duplicate membership: {path}"
		)

	def reject_duplicate_keys(pairs):
		result = {}
		for name, value in pairs:
			if name in result:
				raise AppsStateCorruptError(
					f"pending apps.json contains duplicate keys: {path}"
				)
			result[name] = value
		return result

	try:
		states = json.loads(
			targets["apps.json"].payload,
			object_pairs_hook=reject_duplicate_keys,
		)
	except (TypeError, ValueError) as error:
		raise AppsStateCorruptError(
			f"pending apps.json payload is invalid: {path}"
		) from error
	if not isinstance(states, dict):
		raise AppsStateCorruptError(
			f"pending apps.json payload is not a mapping: {path}"
		)
	if list(states) != app_names:
		difference = "order" if set(states) == set(app_names) else "membership"
		raise AppsStateCorruptError(
			f"pending application {difference} differs between manifests: {path}"
		)
	return _PendingGeneration(generation, targets)


class AppsStateRepository:
	"""Own the application-manifest lock, parsing, publication, and recovery."""

	def __init__(
		self,
		bench_path: str | os.PathLike[str],
		*,
		lock_timeout: float = 10.0,
	):
		if isinstance(bench_path, bytes):
			raise TypeError("bench_path must be text or a path-like object")
		raw_path = os.fspath(bench_path)
		if not isinstance(raw_path, str):
			raise TypeError("bench_path must resolve to text")
		if "\0" in raw_path:
			raise ValueError("bench_path must not contain NUL")
		if isinstance(lock_timeout, bool) or not isinstance(lock_timeout, (int, float)):
			raise TypeError("lock_timeout must be a number")
		lock_timeout = float(lock_timeout)
		if not math.isfinite(lock_timeout) or lock_timeout < 0:
			raise ValueError("lock_timeout must be finite and non-negative")

		self._root_argument = (
			raw_path
			if os.path.isabs(raw_path)
			else os.path.join(os.getcwd(), raw_path)
		)
		self.bench_path = Path(os.path.abspath(self._root_argument))
		self.sites_path = self.bench_path / "sites"
		self.apps_path = self.bench_path / "apps"
		self.apps_txt_path = self.sites_path / "apps.txt"
		self.states_path = self.sites_path / "apps.json"
		self.pending_path = self.sites_path / _PENDING_NAME
		self.lock_timeout = lock_timeout
		self._active_token: AppsStateMutationToken | None = None
		self._active_lock: BenchFileLock | None = None
		self._active_root: SafePath | None = None
		self._active_sites: SafePath | None = None

	def _validated_layout(self) -> tuple[SafePath, SafePath]:
		try:
			root = SafePath.root_argument(self._root_argument)
			sites = SafePath.child_component(root, "sites")
		except (OSError, UnsafePathError) as error:
			raise AppsStateReadError(
				f"Bench state layout is unavailable: {self.bench_path}"
			) from error
		if root.path != self.bench_path:
			raise AppsStateReadError(
				f"Bench state root changed identity: {self.bench_path}"
			)
		if sites.identity is None or not stat.S_ISDIR(sites.identity.mode):
			raise AppsStateReadError(
				f"Bench sites path is not a directory: {self.sites_path}"
			)
		return root, sites

	def _validate_token_identity(self, token: AppsStateMutationToken) -> None:
		if not isinstance(token, AppsStateMutationToken):
			raise TypeError("token must be an AppsStateMutationToken")
		if token.bench_path != self.bench_path:
			raise AppsStateTokenError("mutation token belongs to a different Bench")
		if token.owner_pid != os.getpid():
			raise AppsStateTokenError("mutation token belongs to a different process")
		if token.owner_thread_id != threading.get_ident():
			raise AppsStateTokenError("mutation token belongs to a different thread")
		if self._active_token is not token:
			raise AppsStateTokenError("mutation token has no active lease")
		if self._active_lock is None or not self._active_lock.locked:
			raise AppsStateTokenError("mutation token lease is no longer locked")
		if self._active_root is None:
			raise AppsStateTokenError("mutation token has no active root")
		if self._active_sites is None:
			raise AppsStateTokenError("mutation token has no active sites directory")

	def _validate_token(self, token: AppsStateMutationToken) -> None:
		self._validate_token_identity(token)
		try:
			self._active_lock.revalidate()
			self._active_root.revalidate()
			self._active_sites.revalidate()
			self._active_lock.revalidate()
		except (OSError, UnsafePathError, UnsafeFileTargetError) as error:
			raise AppsStateTokenError(
				"mutation lease filesystem identity changed"
			) from error

	def validate_token(self, *, token: AppsStateMutationToken) -> None:
		"""Validate an adapter's keyword-only lease token without reacquiring."""
		self._validate_token(token)

	@contextmanager
	def mutation(self) -> Iterator[AppsStateMutationToken]:
		if self._active_token is not None:
			raise AppsStateTokenError(
				"nested mutation requires the active token instead of a new lease"
			)
		root, sites = self._validated_layout()
		lock = BenchFileLock(
			root.path,
			_LOCK_NAME,
			timeout=self.lock_timeout,
			location="root",
		)
		with lock:
			token = AppsStateMutationToken(
				bench_path=root.path,
				owner_pid=os.getpid(),
				owner_thread_id=threading.get_ident(),
				lease_id=uuid.uuid4().hex,
			)
			self._active_token = token
			self._active_lock = lock
			self._active_root = root
			self._active_sites = sites
			try:
				self._validate_token(token)
				self._recover_pending_locked(token)
				yield token
			finally:
				self._active_sites = None
				self._active_root = None
				self._active_lock = None
				self._active_token = None

	def read_states(
		self, *, token: AppsStateMutationToken | None = None
	) -> dict | None:
		if token is not None:
			self._validate_token(token)
		elif self.states_path.exists():
			self._validated_layout()
		try:
			payload = _read_regular_text(self.states_path, missing_ok=True)
		finally:
			if token is not None:
				self._validate_token(token)
		if payload is _MISSING:
			return None
		if payload == "":
			raise AppsStateCorruptError(
				f"apps.json is present but empty: {self.states_path}"
			)
		try:
			states = json.loads(payload)
		except (TypeError, ValueError) as error:
			raise AppsStateCorruptError(
				f"apps.json contains invalid JSON: {self.states_path}"
			) from error
		if not isinstance(states, dict):
			raise AppsStateCorruptError(
				f"apps.json must contain an object: {self.states_path}"
			)
		return states

	def _read_pending(
		self, token: AppsStateMutationToken
	) -> _PendingGeneration | None:
		self._validate_token(token)
		try:
			payload = _read_regular_text(self.pending_path, missing_ok=True)
		finally:
			self._validate_token(token)
		if payload is _MISSING:
			return None
		return _parse_pending(payload, self.pending_path)

	def _target_path(self, name: str) -> Path:
		if name == "apps.txt":
			return self.apps_txt_path
		if name == "apps.json":
			return self.states_path
		raise AppsStateCorruptError(f"unknown pending target name: {name}")

	def _target_matches(
		self,
		name: str,
		target: _TargetPayload,
		token: AppsStateMutationToken,
	) -> bool:
		self._validate_token(token)
		try:
			payload = _read_regular_text(self._target_path(name), missing_ok=True)
		finally:
			self._validate_token(token)
		return payload is not _MISSING and _sha256(payload) == target.sha256

	def _targets_match(
		self, record: _PendingGeneration, token: AppsStateMutationToken
	) -> bool:
		return all(
			self._target_matches(name, target, token)
			for name, target in record.targets.items()
		)

	def _atomic_write_locked(
		self,
		path: Path,
		payload: str,
		*,
		mode: int,
		token: AppsStateMutationToken,
	) -> None:
		self._validate_token(token)
		try:
			atomic_write_text(path, payload, mode=mode)
		finally:
			self._validate_token(token)

	def _fsync_sites_locked(self, token: AppsStateMutationToken) -> None:
		self._validate_token(token)
		try:
			fsync_directory(self.sites_path)
		finally:
			self._validate_token(token)

	def _unlink_pending_locked(self, token: AppsStateMutationToken) -> None:
		self._validate_token(token)
		try:
			self.pending_path.unlink()
		finally:
			self._validate_token(token)

	def _apply_pending_locked(
		self, record: _PendingGeneration, token: AppsStateMutationToken
	) -> None:
		self._validate_token(token)
		# Publish structured state first and the legacy membership list last.  The
		# pending record remains the recovery authority for either interruption.
		for name in ("apps.json", "apps.txt"):
			target = record.targets[name]
			if not self._target_matches(name, target, token):
				self._atomic_write_locked(
					self._target_path(name),
					target.payload,
					mode=0o644,
					token=token,
				)
		if not self._targets_match(record, token):
			raise AppsStateCommitUnknownError(
				"published application manifests failed checksum verification"
			)

		persisted = self._read_pending(token)
		if persisted != record:
			raise AppsStateCommitUnknownError(
				"pending generation changed before commit cleanup"
			)
		self._unlink_pending_locked(token)
		self._fsync_sites_locked(token)

	def _recover_pending_locked(self, token: AppsStateMutationToken) -> None:
		self._validate_token(token)
		record = self._read_pending(token)
		if record is not None:
			self._apply_pending_locked(record, token)

	def _build_generation(
		self, apps: Sequence[str], states: Mapping[str, object]
	) -> _PendingGeneration:
		if isinstance(apps, (str, bytes)):
			raise TypeError("apps must be a sequence of application names")
		app_names = list(apps)
		if not all(
			isinstance(app, str)
			and app
			and "\n" not in app
			and "\r" not in app
			for app in app_names
		):
			raise ValueError("each application name must fit on one non-empty line")
		if len(set(app_names)) != len(app_names):
			raise AppsStateInvariantError(
				"application manifest contains duplicate names"
			)
		if not isinstance(states, Mapping):
			raise TypeError("states must be a mapping")
		if not all(isinstance(name, str) for name in states):
			raise TypeError("state keys must be application names")
		if set(states) != set(app_names):
			raise AppsStateInvariantError(
				"apps.txt and apps.json must describe the same applications"
			)
		states_snapshot = {name: states[name] for name in app_names}
		try:
			states_payload = json.dumps(
				states_snapshot,
				indent=4,
				allow_nan=False,
			)
		except (TypeError, ValueError) as error:
			raise AppsStateWriteError(
				"application state could not be serialized"
			) from error
		apps_payload = "\n".join(app_names)
		targets = {
			"apps.txt": _TargetPayload(apps_payload, _sha256(apps_payload)),
			"apps.json": _TargetPayload(states_payload, _sha256(states_payload)),
		}
		return _PendingGeneration(uuid.uuid4().hex, targets)

	def _settle_unknown_locked(
		self, record: _PendingGeneration, token: AppsStateMutationToken
	) -> bool:
		try:
			persisted = self._read_pending(token)
			if persisted is not None:
				if persisted != record:
					raise AppsStateCorruptError(
						"a different pending generation replaced the active commit"
					)
				self._apply_pending_locked(persisted, token)
			if self._targets_match(record, token):
				self._fsync_sites_locked(token)
				return True
		except Exception as recovery_error:
			raise AppsStateCommitUnknownError(
				"application manifest commit state is unknown; recovery remains pending"
			) from recovery_error
		return False

	def publish(
		self,
		apps: Sequence[str],
		states: Mapping[str, object],
		*,
		token: AppsStateMutationToken,
	) -> None:
		self._validate_token(token)
		record = self._build_generation(apps, states)
		try:
			if self._read_pending(token) is not None:
				self._recover_pending_locked(token)
			self._atomic_write_locked(
				self.pending_path,
				_serialize_pending(record),
				mode=0o600,
				token=token,
			)
			persisted = self._read_pending(token)
			if persisted != record:
				raise AppsStateCommitUnknownError(
					"pending generation was not published as requested"
				)
			self._apply_pending_locked(persisted, token)
		except Exception as error:
			if isinstance(error, AppsStateTokenError):
				raise
			if self._settle_unknown_locked(record, token):
				return
			if isinstance(error, BenchStateError):
				raise
			raise AppsStateWriteError(
				"application manifests were not committed"
			) from error
