import errno
import hashlib
import inspect
import json
import multiprocessing
import os
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import bench.bench as bench_module
import bench.utils.state as state_module
from bench.bench import BenchApps
from bench.utils.files import BenchFileLockTimeout
from bench.utils.state import (
	AppsStateCommitUnknownError,
	AppsStateCorruptError,
	AppsStateInvariantError,
	AppsStateRepository,
	AppsStateTokenError,
	AppsStateWriteError,
)


def _assert_contained(test_root, candidate, *, strict=True):
	canonical_root = Path(test_root).resolve(strict=True)
	canonical_candidate = Path(candidate).resolve(strict=strict)
	assert canonical_candidate.is_relative_to(canonical_root)
	return canonical_candidate


def _make_layout(test_root, name="bench"):
	bench_root = Path(test_root) / name
	apps_path = bench_root / "apps"
	sites_path = bench_root / "sites"
	_assert_contained(test_root, apps_path, strict=False)
	apps_path.mkdir(parents=True)
	_assert_contained(test_root, sites_path, strict=False)
	sites_path.mkdir()
	return bench_root


def _make_app(test_root, bench_root, name):
	app_path = bench_root / "apps" / name
	_assert_contained(test_root, app_path, strict=False)
	app_path.mkdir()
	package_path = app_path / name
	_assert_contained(test_root, package_path, strict=False)
	package_path.mkdir()
	for marker in ("hooks.py", "modules.txt", "patches.txt"):
		marker_path = package_path / marker
		_assert_contained(test_root, marker_path, strict=False)
		marker_path.write_text("", encoding="utf-8")
	return app_path


def _bench_stub(bench_root):
	return SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		_root_argument=str(bench_root),
		apps_txt=str(bench_root / "sites" / "apps.txt"),
	)


def _try_mutation_in_child(connection, bench_root, timeout):
	try:
		repository = AppsStateRepository(bench_root, lock_timeout=timeout)
		with repository.mutation():
			connection.send(("acquired", None))
	except BenchFileLockTimeout as error:
		connection.send(("timeout", error.timeout))
	finally:
		connection.close()


def _validate_foreign_token_in_child(connection, bench_root, token):
	try:
		repository = AppsStateRepository(bench_root)
		repository.read_states(token=token)
	except AppsStateTokenError as error:
		connection.send(("rejected", str(error)))
	else:
		connection.send(("accepted", None))
	finally:
		connection.close()


def _update_app_state_in_child(connection, start_event, bench_root, app_name):
	try:
		bench_root = Path(bench_root)
		bench_module.get_current_version = (
			lambda app, _bench: f"{app}-child-version"
		)
		bench_module.is_git_repo = lambda _path: False
		apps = BenchApps(_bench_stub(bench_root))
		connection.send("ready")
		if not start_event.wait(5):
			raise TimeoutError("concurrent writer start event was not released")
		apps.update_apps_states(app_name=app_name)
		connection.send("done")
	except Exception as error:
		connection.send(("error", type(error).__name__))
	finally:
		connection.close()


def _pause_state_writer_before_membership_replace(connection, test_root, bench_root):
	test_root = Path(test_root).resolve(strict=True)
	bench_root = Path(bench_root).resolve(strict=True)
	repository = AppsStateRepository(bench_root)
	real_atomic_write = state_module.atomic_write_text

	def pause_before_replace(path, content, *, mode=None):
		target = Path(path)
		_assert_contained(test_root, target, strict=target.exists())
		if target == repository.apps_txt_path:
			file_descriptor, temporary_name = tempfile.mkstemp(
				prefix=".apps.txt.kill-test.", dir=target.parent
			)
			temporary_path = Path(temporary_name)
			_assert_contained(test_root, temporary_path, strict=True)
			with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
				handle.write(content)
				handle.flush()
				os.fsync(handle.fileno())
			connection.send("ready")
			connection.recv()
			return
		return real_atomic_write(path, content, mode=mode)

	state_module.atomic_write_text = pause_before_replace
	states = {
		"frappe": {"idx": 1, "version": "1.0"},
		"alpha": {"idx": 2, "version": "1.0"},
	}
	with repository.mutation() as token:
		repository.publish(["frappe", "alpha"], states, token=token)


def _spawn_result(target, args, *, timeout=5):
	context = multiprocessing.get_context("spawn")
	receiver, sender = context.Pipe(duplex=False)
	process = context.Process(target=target, args=(sender, *args))
	process.start()
	sender.close()
	try:
		assert receiver.poll(timeout), "child process did not report in time"
		result = receiver.recv()
		process.join(timeout)
		assert process.exitcode == 0
		return result
	finally:
		receiver.close()
		if process.is_alive():
			process.terminate()
			process.join(timeout)


def test_repository_constructor_is_lazy_for_a_future_bench(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = test_root / "future-bench"
	_assert_contained(test_root, bench_root, strict=False)

	repository = AppsStateRepository(bench_root)

	assert repository.bench_path == bench_root
	assert repository.read_states() is None
	assert not bench_root.exists()


def test_mutation_adapter_token_parameters_are_keyword_only():
	for callable_object in (
		BenchApps.sync,
		BenchApps.update_apps_states,
		BenchApps.set_states,
		AppsStateRepository.publish,
		AppsStateRepository.read_states,
		AppsStateRepository.validate_token,
	):
		parameter = inspect.signature(callable_object).parameters["token"]
		assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


@pytest.mark.parametrize("payload", ["", "{", "[]"])
def test_zero_byte_invalid_and_non_mapping_apps_json_are_corrupt(tmp_path, payload):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	target = bench_root / "sites" / "apps.json"
	_assert_contained(test_root, target, strict=False)
	target.write_text(payload, encoding="utf-8")

	with pytest.raises(AppsStateCorruptError):
		AppsStateRepository(bench_root).read_states()


def test_invalid_pending_generation_is_typed_corruption(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	pending = bench_root / "sites" / ".apps-state.pending.json"
	_assert_contained(test_root, pending, strict=False)
	pending.write_text("", encoding="utf-8")

	with pytest.raises(AppsStateCorruptError):
		with AppsStateRepository(bench_root).mutation():
			pass


@pytest.mark.parametrize(
	("apps_payload", "states_payload"),
	[
		("frappe\nalpha", '{"frappe": {}, "beta": {}}'),
		("frappe\nalpha", '{"alpha": {}, "frappe": {}}'),
		("frappe\nfrappe", '{"frappe": {}}'),
	],
)
def test_checksum_valid_pending_requires_matching_unique_membership_and_order(
	tmp_path, apps_payload, states_payload
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	record = {
		"version": 1,
		"generation": "valid-checksums-invalid-manifest",
		"targets": {
			"apps.txt": {
				"payload": apps_payload,
				"sha256": hashlib.sha256(apps_payload.encode()).hexdigest(),
			},
			"apps.json": {
				"payload": states_payload,
				"sha256": hashlib.sha256(states_payload.encode()).hexdigest(),
			},
		},
	}
	repository.pending_path.write_text(json.dumps(record), encoding="utf-8")

	with pytest.raises(AppsStateCorruptError, match="membership|order|duplicate"):
		with repository.mutation():
			pass

	assert not repository.apps_txt_path.exists()
	assert not repository.states_path.exists()
	assert repository.pending_path.exists()


def test_mutation_token_is_bench_process_and_lease_bound(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_one = _make_layout(test_root, "bench-one")
	bench_two = _make_layout(test_root, "bench-two")
	repository_one = AppsStateRepository(bench_one)
	repository_two = AppsStateRepository(bench_two)

	with repository_one.mutation() as token:
		assert repository_one.read_states(token=token) is None
		with pytest.raises(AppsStateTokenError, match="different Bench"):
			repository_two.read_states(token=token)

		result = _spawn_result(
			_validate_foreign_token_in_child, (str(bench_one), token)
		)
		assert result[0] == "rejected"
		assert "different process" in result[1]

	with pytest.raises(AppsStateTokenError, match="active lease"):
		repository_one.read_states(token=token)


def test_mutation_token_rejects_foreign_thread_before_any_state_io(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	errors = []
	state_io = []
	lock_io = []

	with repository.mutation() as token:
		assert token.owner_thread_id == threading.get_ident()

		def forbid_state_io(*_args, **_kwargs):
			state_io.append(True)
			raise AssertionError("foreign thread reached state I/O")

		def forbid_lock_io():
			lock_io.append(True)
			raise AssertionError("foreign thread reached lock I/O")

		monkeypatch.setattr(state_module, "_read_regular_text", forbid_state_io)
		monkeypatch.setattr(repository._active_lock, "revalidate", forbid_lock_io)

		def read_with_foreign_thread():
			try:
				repository.read_states(token=token)
			except Exception as error:
				errors.append(error)

		thread = threading.Thread(target=read_with_foreign_thread)
		thread.start()
		thread.join(5)
		assert not thread.is_alive()

	assert len(errors) == 1
	assert isinstance(errors[0], AppsStateTokenError)
	assert "different thread" in str(errors[0])
	assert state_io == []
	assert lock_io == []


def test_two_threads_cannot_use_one_token_to_mix_manifest_generations(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	start = threading.Event()
	foreign_errors = []

	with repository.mutation() as token:
		def publish_foreign_generation():
			start.wait(5)
			try:
				repository.publish(
					["frappe", "foreign"],
					{"frappe": {"idx": 1}, "foreign": {"idx": 2}},
					token=token,
				)
			except Exception as error:
				foreign_errors.append(error)

		thread = threading.Thread(target=publish_foreign_generation)
		thread.start()
		start.set()
		repository.publish(
			["frappe", "owner"],
			{"frappe": {"idx": 1}, "owner": {"idx": 2}},
			token=token,
		)
		thread.join(5)
		assert not thread.is_alive()

	assert len(foreign_errors) == 1
	assert isinstance(foreign_errors[0], AppsStateTokenError)
	assert json.loads(repository.states_path.read_text(encoding="utf-8")) == {
		"frappe": {"idx": 1},
		"owner": {"idx": 2},
	}
	assert repository.apps_txt_path.read_text(encoding="utf-8") == "frappe\nowner"


def test_repository_lock_times_out_across_processes(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)

	with repository.mutation():
		result = _spawn_result(
			_try_mutation_in_child, (str(bench_root), 0.1)
		)

	assert result == ("timeout", 0.1)


def test_root_lock_survives_sites_replacement_and_old_owner_fails_closed(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root, lock_timeout=0.1)
	old_sites = bench_root / "sites-old"
	new_sites = bench_root / "sites"
	write_attempts = []
	real_atomic_write = state_module.atomic_write_text

	with repository.mutation() as token:
		assert repository._active_lock.lock_path.parent == bench_root
		_assert_contained(test_root, new_sites)
		new_sites.rename(old_sites)
		_assert_contained(test_root, new_sites, strict=False)
		new_sites.mkdir()

		result = _spawn_result(
			_try_mutation_in_child,
			(str(bench_root), 0.1),
		)
		assert result == ("timeout", 0.1)

		def record_write(path, content, *, mode=None):
			write_attempts.append(Path(path))
			return real_atomic_write(path, content, mode=mode)

		monkeypatch.setattr(state_module, "atomic_write_text", record_write)
		with pytest.raises(AppsStateTokenError, match="filesystem identity"):
			repository.publish([], {}, token=token)

	assert write_attempts == []
	assert list(new_sites.iterdir()) == []
	assert (bench_root / ".apps-state.lock").is_file()


@pytest.mark.parametrize("replacement", ["unlink", "replace"])
def test_locked_state_fails_closed_if_root_lock_inode_changes(
	tmp_path, monkeypatch, replacement
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	state_io = []

	with repository.mutation() as token:
		lock_path = repository._active_lock.lock_path
		_assert_contained(test_root, lock_path)
		if replacement == "unlink":
			lock_path.unlink()
		else:
			moved_lock = bench_root / ".apps-state.old-lock"
			_assert_contained(test_root, moved_lock, strict=False)
			lock_path.rename(moved_lock)
			_assert_contained(test_root, lock_path, strict=False)
			lock_path.write_text("replacement", encoding="utf-8")

		def forbid_state_io(*_args, **_kwargs):
			state_io.append(True)
			raise AssertionError("state I/O followed an invalid lock inode")

		monkeypatch.setattr(state_module, "_read_regular_text", forbid_state_io)
		with pytest.raises(AppsStateTokenError, match="filesystem identity"):
			repository.read_states(token=token)

	assert state_io == []


def test_bench_like_stub_falls_back_to_name_for_state_root(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	stub = SimpleNamespace(
		name=str(bench_root),
		cwd=str(bench_root),
		apps_txt=str(bench_root / "sites" / "apps.txt"),
	)

	apps = BenchApps(stub)

	assert apps.repository.bench_path == bench_root
	assert apps.states == {}


def test_concurrent_bench_writers_serialize_and_reload_before_update(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	_make_app(test_root, bench_root, "frappe")
	_make_app(test_root, bench_root, "alpha")
	states_path = bench_root / "sites" / "apps.json"
	_assert_contained(test_root, states_path, strict=False)
	states_path.write_text("{}", encoding="utf-8")

	context = multiprocessing.get_context("spawn")
	start_event = context.Event()
	processes = []
	receivers = []
	for app_name in ("frappe", "alpha"):
		receiver, sender = context.Pipe(duplex=False)
		process = context.Process(
			target=_update_app_state_in_child,
			args=(sender, start_event, str(bench_root), app_name),
		)
		process.start()
		sender.close()
		processes.append(process)
		receivers.append(receiver)
	try:
		for receiver in receivers:
			assert receiver.poll(5)
			assert receiver.recv() == "ready"
		start_event.set()
		for receiver in receivers:
			assert receiver.poll(5)
			assert receiver.recv() == "done"
		for process in processes:
			process.join(5)
			assert process.exitcode == 0
	finally:
		for receiver in receivers:
			receiver.close()
		for process in processes:
			if process.is_alive():
				process.terminate()
				process.join(5)

	published = json.loads(states_path.read_text(encoding="utf-8"))
	assert list(published) == ["frappe", "alpha"]
	assert published["frappe"]["version"] == "frappe-child-version"
	assert published["alpha"]["version"] == "alpha-child-version"


def test_nested_publication_with_token_does_not_reacquire_lock(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	acquisitions = []
	real_acquire = state_module.BenchFileLock.acquire

	def count_acquire(lock):
		acquisitions.append(lock.lock_path)
		return real_acquire(lock)

	monkeypatch.setattr(state_module.BenchFileLock, "acquire", count_acquire)
	with repository.mutation() as token:
		repository.publish([], {}, token=token)

	assert len(acquisitions) == 1
	assert repository.read_states() == {}


def test_publication_rejects_duplicate_application_names_before_writing(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)

	with repository.mutation() as token:
		with pytest.raises(AppsStateInvariantError, match="duplicate"):
			repository.publish(
				["frappe", "frappe"],
				{"frappe": {"idx": 1}},
				token=token,
			)

	assert not repository.apps_txt_path.exists()
	assert not repository.states_path.exists()
	assert not repository.pending_path.exists()


@pytest.mark.parametrize(
	("apps", "states"),
	[
		(["frappe", "alpha"], {"frappe": {"idx": 1}}),
		(["frappe"], {"frappe": {"idx": 1}, "alpha": {"idx": 2}}),
	],
)
def test_publication_rejects_state_membership_mismatch_before_writing(
	tmp_path, apps, states
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)

	with repository.mutation() as token:
		with pytest.raises(AppsStateInvariantError, match="same applications"):
			repository.publish(apps, states, token=token)

	assert not repository.apps_txt_path.exists()
	assert not repository.states_path.exists()
	assert not repository.pending_path.exists()


def test_publication_serializes_states_in_application_order(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	states = {
		"alpha": {"idx": 2},
		"frappe": {"idx": 1},
	}

	with repository.mutation() as token:
		repository.publish(["frappe", "alpha"], states, token=token)

	published = json.loads(
		repository.states_path.read_text(encoding="utf-8"),
		object_pairs_hook=dict,
	)
	assert list(published) == ["frappe", "alpha"]
	assert repository.apps_txt_path.read_text(encoding="utf-8") == "frappe\nalpha"


def test_publication_snapshots_states_before_pending_io(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	states = {"frappe": {"version": "snapshotted"}}
	real_atomic_write = state_module.atomic_write_text

	def mutate_input_before_pending_write(path, content, *, mode=None):
		if Path(path) == repository.pending_path:
			states["frappe"]["version"] = "mutated-later"
		return real_atomic_write(path, content, mode=mode)

	monkeypatch.setattr(
		state_module,
		"atomic_write_text",
		mutate_input_before_pending_write,
	)
	with repository.mutation() as token:
		repository.publish(["frappe"], states, token=token)

	assert states == {"frappe": {"version": "mutated-later"}}
	assert repository.read_states() == {"frappe": {"version": "snapshotted"}}


def test_no_token_bench_update_reloads_state_inside_each_lock(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	_make_app(test_root, bench_root, "frappe")
	_make_app(test_root, bench_root, "alpha")
	states_path = bench_root / "sites" / "apps.json"
	_assert_contained(test_root, states_path, strict=False)
	states_path.write_text("{}", encoding="utf-8")
	first = BenchApps(_bench_stub(bench_root))
	second = BenchApps(_bench_stub(bench_root))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda app, _bench: f"{app}-version"
	)
	monkeypatch.setattr(bench_module, "is_git_repo", lambda _path: False)

	first.update_apps_states(app_name="frappe")
	second.update_apps_states(app_name="alpha")

	published = json.loads(states_path.read_text(encoding="utf-8"))
	assert list(published) == ["frappe", "alpha"]
	assert published["frappe"]["version"] == "frappe-version"
	assert published["alpha"]["version"] == "alpha-version"


def test_publication_preserves_frappe_first_and_non_frappe_order(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	for app in ("frappe", "beta", "alpha"):
		_make_app(test_root, bench_root, app)
	real_listdir = bench_module.os.listdir

	def ordered_listdir(path):
		if Path(path) == bench_root / "apps":
			return ["beta", "frappe", "alpha"]
		return real_listdir(path)

	monkeypatch.setattr(bench_module.os, "listdir", ordered_listdir)
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda app, _bench: f"{app}-version"
	)
	apps = BenchApps(_bench_stub(bench_root))

	apps.sync()

	assert apps.apps == ["frappe", "beta", "alpha"]
	assert (bench_root / "sites" / "apps.txt").read_text(encoding="utf-8") == (
		"frappe\nbeta\nalpha"
	)
	states = json.loads(
		(bench_root / "sites" / "apps.json").read_text(encoding="utf-8")
	)
	assert list(states) == ["frappe", "beta", "alpha"]
	assert [states[app]["idx"] for app in states] == [1, 2, 3]
	assert all(
		set(state) == {"resolution", "required", "idx", "version"}
		for state in states.values()
	)


def test_missing_frappe_in_nonempty_app_tree_aborts_without_publication(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	_make_app(test_root, bench_root, "alpha")
	apps_txt = bench_root / "sites" / "apps.txt"
	states_path = bench_root / "sites" / "apps.json"
	apps_txt.write_text("published-app", encoding="utf-8")
	states_path.write_text('{"published-app": {}}', encoding="utf-8")
	apps = BenchApps(_bench_stub(bench_root))
	monkeypatch.setattr(
		bench_module, "get_current_version", lambda _app, _bench: "1.0"
	)

	with pytest.raises(AppsStateInvariantError, match="frappe"):
		apps.sync()

	assert apps_txt.read_text(encoding="utf-8") == "published-app"
	assert states_path.read_text(encoding="utf-8") == '{"published-app": {}}'


def test_pending_generation_recovers_after_writer_is_killed_before_replace(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	apps_txt = bench_root / "sites" / "apps.txt"
	states_path = bench_root / "sites" / "apps.json"
	apps_txt.write_text("frappe", encoding="utf-8")
	states_path.write_text('{"frappe": {"idx": 1}}', encoding="utf-8")
	_assert_contained(test_root, apps_txt)
	_assert_contained(test_root, states_path)

	context = multiprocessing.get_context("spawn")
	parent_connection, child_connection = context.Pipe(duplex=True)
	process = context.Process(
		target=_pause_state_writer_before_membership_replace,
		args=(child_connection, str(test_root), str(bench_root)),
	)
	process.start()
	child_connection.close()
	try:
		assert parent_connection.poll(5), "writer did not reach the pre-replace seam"
		assert parent_connection.recv() == "ready"
		process.terminate()
		process.join(5)
		assert process.exitcode is not None and process.exitcode != 0
	finally:
		parent_connection.close()
		if process.is_alive():
			process.terminate()
			process.join(5)

	assert apps_txt.read_text(encoding="utf-8") == "frappe"
	assert json.loads(states_path.read_text(encoding="utf-8")) == {
		"frappe": {"idx": 1, "version": "1.0"},
		"alpha": {"idx": 2, "version": "1.0"},
	}
	pending_path = bench_root / "sites" / ".apps-state.pending.json"
	pending = json.loads(pending_path.read_text(encoding="utf-8"))
	assert pending["version"] == 1
	assert set(pending["targets"]) == {"apps.txt", "apps.json"}
	for target in pending["targets"].values():
		assert hashlib.sha256(target["payload"].encode()).hexdigest() == target["sha256"]

	repository = AppsStateRepository(bench_root)
	with repository.mutation() as token:
		recovered = repository.read_states(token=token)

	assert recovered == {
		"frappe": {"idx": 1, "version": "1.0"},
		"alpha": {"idx": 2, "version": "1.0"},
	}
	assert apps_txt.read_text(encoding="utf-8") == "frappe\nalpha"
	assert not pending_path.exists()


def test_pending_write_failure_preserves_published_pair(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	apps_txt = bench_root / "sites" / "apps.txt"
	states_path = bench_root / "sites" / "apps.json"
	apps_txt.write_text("old-app", encoding="utf-8")
	states_path.write_text('{"old-app": {}}', encoding="utf-8")
	repository = AppsStateRepository(bench_root)
	real_atomic_write = state_module.atomic_write_text

	def fail_pending(path, content, *, mode=None):
		if Path(path) == repository.pending_path:
			raise OSError("injected pending write failure")
		return real_atomic_write(path, content, mode=mode)

	monkeypatch.setattr(state_module, "atomic_write_text", fail_pending)
	with repository.mutation() as token:
		with pytest.raises(AppsStateWriteError):
			repository.publish(["new-app"], {"new-app": {}}, token=token)

	assert apps_txt.read_text(encoding="utf-8") == "old-app"
	assert states_path.read_text(encoding="utf-8") == '{"old-app": {}}'
	assert not repository.pending_path.exists()


def test_post_fsync_error_is_resolved_by_locked_reread(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	real_fsync_directory = state_module.fsync_directory
	calls = []

	def fsync_then_report_error(directory):
		real_fsync_directory(directory)
		calls.append(Path(directory))
		if len(calls) == 1:
			raise OSError("injected post-fsync report")

	monkeypatch.setattr(state_module, "fsync_directory", fsync_then_report_error)
	with repository.mutation() as token:
		repository.publish(["frappe"], {"frappe": {"idx": 1}}, token=token)

	assert len(calls) == 2
	assert repository.read_states() == {"frappe": {"idx": 1}}
	assert not repository.pending_path.exists()


@pytest.mark.parametrize("error_number", [errno.EACCES, errno.EBADF])
def test_persistent_directory_fsync_failure_reports_commit_state_unknown(
	tmp_path, monkeypatch, error_number
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)

	def fail_directory_fsync(_directory):
		raise OSError(error_number, "injected persistent directory fsync failure")

	monkeypatch.setattr(
		state_module,
		"fsync_directory",
		fail_directory_fsync,
		raising=False,
	)
	with repository.mutation() as token:
		with pytest.raises(AppsStateCommitUnknownError):
			repository.publish(["frappe"], {"frappe": {"idx": 1}}, token=token)

	assert repository.read_states() == {"frappe": {"idx": 1}}


def test_persistent_recovery_failure_reports_commit_state_unknown(
	tmp_path, monkeypatch
):
	test_root = tmp_path.resolve(strict=True)
	bench_root = _make_layout(test_root)
	repository = AppsStateRepository(bench_root)
	real_atomic_write = state_module.atomic_write_text

	def fail_json_target(path, content, *, mode=None):
		if Path(path) == repository.states_path:
			raise OSError("injected persistent target failure")
		return real_atomic_write(path, content, mode=mode)

	monkeypatch.setattr(state_module, "atomic_write_text", fail_json_target)
	with repository.mutation() as token:
		with pytest.raises(AppsStateCommitUnknownError):
			repository.publish(["frappe"], {"frappe": {}}, token=token)

	assert repository.pending_path.exists()
