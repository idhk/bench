# R4 state-consistency audit

## Scope and verdicts

- Worktree: `/Users/mac/dev/frappe-bench/.orchestration/worktrees/r4-state-consistency`
- Branch: `audit/r4-state-consistency`
- Audited base/HEAD: `6dbfd026e3cb4ccd26725baba08e1a6f48e81588`
- Required interpreter: `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python` (`Python 3.14.5`)
- Production code and existing tests were not changed. Dynamic evidence was produced only below a freshly created and verified `/private/tmp/r4-state-consistency.793i7g` directory (`drwx------`, UID 501, not a symlink, real path under `/private/tmp`).

| Defect | Severity | Verdict | Short conclusion |
|---|---:|---|---|
| F-05 | P1 | **CONFIRMED** | `apps.txt` and `apps.json` are truncated and rewritten in place, with no per-Bench lock. A killed writer left either `apps.txt` or `apps.json` at zero bytes, and two coordinated real `BenchApps.sync()` processes produced invalid JSON while both exited 0. |
| F-10 | P2 | **CONFIRMED** | A package-freeze exception and a successful empty package inventory both become `[]`; callers cannot distinguish EMPTY from UNKNOWN. A nonzero command that emits stdout is also accepted as successful partial output by `get_cmd_output`. |
| F-13 | P2 | **CONFIRMED** | Missing `excluded_apps.txt` and an I/O failure opening it both become `[]`. The error path therefore means “exclude nothing,” exactly like an absent optional file. |

No assigned defect is `NOT REPRODUCED` or `INSUFFICIENT EVIDENCE` at this base.

## Artifact relationships and ownership today

| Artifact | Current producer/source | Current consumers | Observed semantics |
|---|---|---|---|
| `<bench>/apps/` | Clone/link/remove flows in `bench/app.py:188-229`; package installation then calls state sync at `bench/app.py:935-966`. | `BenchApps.initialize_apps`, `bench/bench.py:282-292`. | The directory is the membership source used by sync. Only directories passing `is_frappe_app` (`bench/utils/__init__.py:62-72`) are included; `frappe` is forced first. |
| `<bench>/sites/apps.txt` | Direct writes in `BenchApps.sync`, `bench/bench.py:273-276`; a second direct write exists in the legacy `apps.json` migration branch at `bench/bench.py:201-208`. | Shell completions at `bench/commands/completions.py:620-624,798-802`; clone/setup at `bench/utils/bench.py:559-563`; external Frappe consumers are outside this repository. | Derived newline-delimited membership/order. No version or generation marker. |
| `<bench>/sites/apps.json` | `BenchApps.update_apps_states`, direct write at `bench/bench.py:261-262`. | Loaded once per cached `Bench` construction by `set_states`, `bench/bench.py:177-190`; dependency-resolution fallback reads `bench.apps.states` at `bench/app.py:810-819`. | Derived per-app metadata. Missing means `{}` plus a later migration path; a zero-byte file also loads as `{}` but, because it exists, does **not** enter the missing-file migration path. Invalid nonempty JSON raises `JSONDecodeError`. |
| Environment package-freeze output | `uv pip freeze --python ...` or `<python> -m pip freeze`, `bench/bench.py:160-168`. | `Bench.get_installed_apps`, then default app selection for development dependencies at `bench/utils/bench.py:80-94`. | Live package evidence is intersected with `apps/` and exclusions. Command failure is silently converted to an empty list. |
| `<bench>/sites/excluded_apps.txt` | Read/modify/write helpers at `bench/app.py:628-656`; CLI entry points at `bench/commands/make.py:224-238`; `pull_apps` can append at `bench/app.py:1013-1025`. | `Bench.excluded_apps`, `bench/bench.py:88-94`; installed-app filtering at `bench/bench.py:170-174`; pull filtering at `bench/app.py:985-1015`. | Optional newline-delimited user intent. Missing is legitimately empty; all caught I/O failures are incorrectly treated the same way. |

The `apps.json` documented at `README.md:215-240` is an easy-installer input and is not `<bench>/sites/apps.json`; it should not be folded into this state repository merely because the basename matches.

## F-05 — non-atomic, unlocked manifest synchronization

**Verdict: CONFIRMED (P1).**

### Static evidence

1. `BenchApps.__init__` snapshots `apps/` and loads `apps.json` before a later sync (`bench/bench.py:177-190`). `Bench` is process-local cached via `@lru_cache` (`bench/bench.py:60-69`), not synchronized across processes.
2. `sync()` takes another `apps/` snapshot and opens `apps.txt` with mode `"w"` (`bench/bench.py:264-276`). Opening truncates the published file before the payload is written.
3. It then calls `update_apps_states()` (`bench/bench.py:278-280`), which mutates the state previously loaded into memory, executes optional version/Git lookups (`bench/bench.py:219-259`), and only then opens `apps.json` with mode `"w"` (`bench/bench.py:261-262`). `json.dumps(...)` is evaluated after the target has already been opened/truncated.
4. If `apps.json` is absent, the migration branch can rewrite `apps.txt` a second time and then perform per-app version reads (`bench/bench.py:201-217`) before reaching the JSON write.
5. Neither file is written through a same-directory temporary file, `os.replace`, or an `fsync`; neither method takes a lock. A focused search for `os.replace`, temporary-file helpers, or file-lock primitives in `bench/bench.py` and `bench/app.py` returned no matches (exit 1).
6. App installation mutates the directory and environment before sync: clone/link at `bench/app.py:188-206`, Python install at `bench/app.py:935-953`, optional Yarn install at `bench/app.py:960-964`, then sync at line 966. Removal similarly uninstalls/moves or deletes before the later `Bench.uninstall()` sync (`bench/bench.py:126-140`, `bench/bench.py:323-325`, `bench/app.py:209-229`). A lock confined only to `sync()` would therefore not serialize the complete logical mutation.
7. `initialize_apps()` catches both a missing `apps/` directory and failure to find `frappe` as an empty app set (`bench/bench.py:282-292`). A nonempty but invariant-broken tree is therefore destructive “empty,” not UNKNOWN.

### Exact write order and interruption windows

| Order | Operation | Observable state if interrupted/fails here |
|---:|---|---|
| 0 | `Bench(path)` enumerates `apps/` and reads `apps.json`. | A long-lived/cached instance can begin from a stale JSON generation. |
| 1 | Get/remove operations mutate `apps/` and the Python environment. | Directory, package-freeze output, `apps.txt`, and `apps.json` can describe different generations before sync begins. |
| 2 | `sync()` re-enumerates `apps/`. | Another process may mutate the directory immediately after this snapshot. |
| 3 | Open `apps.txt` with `"w"` (truncate), write, close. | Kill/write failure can leave zero/partial `apps.txt` while `apps.json` remains old. A partial newline list can be syntactically valid but silently omit apps. |
| 4 | Optional missing-JSON migration reorders `frappe` and opens/writes `apps.txt` again. | A second independent truncation window exists. Version discovery can then fail with new `apps.txt` and no `apps.json`. |
| 5 | Prune cached states and calculate optional version/Git metadata. | Any exception leaves new `apps.txt` with old `apps.json`. |
| 6 | Open `apps.json` with `"w"` (truncate), serialize, write, close. | Kill, serialization failure, or write failure leaves zero/partial JSON with new `apps.txt`. A zero-byte JSON is silently read as `{}` on the next construction; a partial JSON prevents `Bench` construction. |
| 7 | Return without file or directory `fsync`. | Process-level success does not establish explicit power-loss durability. |

There is no ordering of two independent `os.replace` calls that alone makes the pair transactional. Atomic per-file replacement prevents zero/partial targets; a crash between two replacements can still leave complete files from different generations. This limitation must be stated rather than calling the pair atomic.

### Safe dynamic evidence

The harness used real `BenchApps.sync()` calls against fake Frappe apps under the verified temp root. Patches only inserted deterministic barriers around the existing `open(..., "w")`; no repository or production Bench state was targeted.

- **Kill after `apps.txt` was opened/truncated:** child exit was `-9`; `apps.txt == b""`; `apps.json` remained the exact 24-byte sentinel.
- **Kill after `apps.json` was opened/truncated:** child exit was `-9`; `apps.txt` had the new complete `frappe\nalpha` list; `apps.json` was zero bytes.
- **Two concurrent syncs:** two forked processes first loaded the same `{}` state. Process A synced app `a` and paused after truncating `apps.json`; process B synced `very_long_application_name` to completion; A then resumed through its older open descriptor. Both children exited 0. `apps.txt` remained a complete three-app list, but final `apps.json` failed with `JSONDecodeError: Extra data` at byte 150 (174 bytes total). Other valid schedules can instead produce last-writer-wins loss of one state update.
- **Invalid directory invariant:** with a valid `apps/alpha` tree but no `apps/frappe`, and seeded manifests containing `alpha`, construction exposed `[]`; `sync()` wrote empty `apps.txt` and `{}` to `apps.json` while `apps/alpha` still existed.

These are concrete realizable process schedules under the current open/truncate/write sequence, not claims about a power-loss/filesystem implementation.

### Existing test coverage and minimal regression tests

The only focused unit test is the happy-path `TestUtils.test_app_states` (`bench/tests/test_utils.py:47-100`). It verifies normal deletion/addition in memory and on disk but has no write failure, corruption, interruption, invariant, or concurrency assertion. Integration assertions at `bench/tests/test_init.py:116-122,169-185` only check normal creation/removal.

Add isolated tests, preferably in `bench/tests/test_state_consistency.py`:

1. `test_sync_write_failure_preserves_published_files`: seed both files, inject failure while writing the temp file, assert byte-for-byte old targets remain, an explicit exception escapes, and temporary files are cleaned.
2. `test_sync_serializes_processes_and_reloads_state_under_lock`: process A holds the per-Bench lock; process B gets a deterministic typed timeout. After release, B retries, reloads current JSON inside the lock, and the result is valid JSON containing both app-specific updates rather than a lost update.
3. `test_killed_temp_writer_preserves_target`: in a test-owned temp Bench, kill a subprocess after its temp file is opened but before `os.replace`; the original target must remain complete.
4. `test_missing_frappe_is_not_empty`: a nonempty valid app tree without `frappe` raises a typed invariant/discovery error and leaves both manifests unchanged.
5. `test_zero_byte_apps_json_is_corrupt_not_missing`: construction or sync raises a typed corruption error rather than accepting `{}` and suppressing migration.
6. `test_sync_pair_recovery`: interrupt after the first per-file replacement; the next lock owner detects the durable pending generation and finishes or rolls it back before publishing state to readers.

## F-10 — package-freeze failure becomes empty inventory

**Verdict: CONFIRMED (P2).**

### Static evidence and impact

- `Bench.get_installed_apps()` catches every exception from either freeze command and assigns `installed_packages = []` (`bench/bench.py:160-169`). It then returns the intersection with discovered apps and exclusions (`bench/bench.py:170-174`). A successful empty freeze and an execution/configuration/permission failure are indistinguishable.
- The default path in `install_python_dev_dependencies()` calls this method when no explicit app selection is supplied (`bench/utils/bench.py:80-94`). UNKNOWN therefore silently becomes “install dev dependencies for zero apps.”
- Removing only the caller's broad `except` is insufficient. `get_cmd_output()` catches `CalledProcessError` and, when the failed command emitted stdout, returns that stdout instead of raising (`bench/utils/__init__.py:259-270`). A failed freeze can therefore also be accepted as a successful partial package inventory.

### Safe dynamic evidence

- With a fake Bench whose `apps/` contained `frappe` and `alpha`, mocking a successful empty freeze returned `[]`.
- Mocking the same dependency to raise `RuntimeError("freeze failed")` also returned `[]`; equality was `True` and the discovered app list remained `['frappe', 'alpha']`.
- A temp Python command printed `partial-package-output` and exited 7. Direct execution returned exit 7. Passing the identical command to `get_cmd_output()` returned `'partial-package-output\n'` and the outer probe exited 0, confirming acceptance of partial stdout from a failed command.

### Minimal regression tests

1. `test_package_inventory_successfully_empty_is_known_empty`: a successful command with empty stdout returns an explicit known-empty result (or `[]` if the API keeps success as a plain list).
2. `test_package_inventory_failure_is_unknown`: nonzero/no-output, nonzero/partial-output, missing executable, timeout, and decode failure each raise `PackageInventoryError` with command, exit code/cause, and stderr context; none returns `[]`.
3. `test_auto_dev_dependencies_abort_on_unknown_inventory`: the no-explicit-app caller fails nonzero and does not silently skip work. An explicitly supplied app list should not require freeze inventory.

## F-13 — excluded-app read error becomes empty exclusions

**Verdict: CONFIRMED (P2).**

### Static evidence and impact

- `Bench.excluded_apps` catches all `Exception` values and returns `[]` (`bench/bench.py:88-94`).
- `get_excluded_apps()` catches all `OSError` values and returns `[]` (`bench/app.py:628-633`). `FileNotFoundError` is the valid optional-file case; `PermissionError`, `IsADirectoryError`, transient I/O errors, and descriptor exhaustion are not empty configuration.
- `add_to_excluded_apps_txt` and `remove_from_excluded_apps_txt` do unlocked read/modify/write operations followed by a direct truncating write (`bench/app.py:636-656`). On a read failure, add can rebuild from an empty list and overwrite prior exclusions; remove becomes a silent no-op. Two concurrent updates can lose one another.
- `pull_apps()` consumes the broad-catch `Bench.excluded_apps` list (`bench/app.py:982-1015`). An UNKNOWN exclusion file therefore permits pulls of every app, the unsafe direction for a protective opt-out.
- The add helper validates against `os.listdir("apps")`, which is CWD-relative, while it reads/writes using `bench_path` (`bench/app.py:636-649`). Programmatic callers outside the target Bench can validate the wrong directory. This is an adjacent confirmed consistency hazard, not a separate assigned defect.

### Safe dynamic evidence

Three temp Benches were tested through both public readers:

| State | `get_excluded_apps(path)` | `Bench(path).excluded_apps` |
|---|---|---|
| file missing | `[]` | `[]` |
| zero-byte file | `['']` | `['']` |
| path is a directory (`IsADirectoryError`) | `[]` | `[]` |

Although the zero-byte representation is oddly `['']`, all three states exclude no named app. A valid optional-empty state and an I/O failure therefore have the same operational meaning.

### Minimal regression tests

1. `test_missing_excluded_file_is_known_empty`: only `FileNotFoundError` maps to an empty set.
2. `test_empty_excluded_file_normalizes_to_empty`: blank lines normalize to `[]`, not `['']`.
3. `test_excluded_file_read_errors_are_unknown`: `PermissionError`, `IsADirectoryError`, decode error, and generic I/O error raise `ExcludedAppsReadError`; pull/install filtering must abort instead of treating them as no exclusions.
4. `test_excluded_read_modify_write_is_locked_and_atomic`: two coordinated add/remove operations serialize, preserve both intents, and leave either the old or complete new file after injected write failure.
5. `test_excluded_validation_uses_bench_path`: change CWD away from the Bench and confirm validation and write both target the passed Bench.

## Required design

### 1. Explicit state/error taxonomy

Do not overload `[]` or `{}` with all meanings. The API should distinguish at least:

| State | Examples | Required handling |
|---|---|---|
| `KNOWN_EMPTY` | Successful freeze with no packages; missing optional `excluded_apps.txt`; explicitly valid empty Bench during initialization. | Return an empty collection with a success status. |
| `KNOWN` | Valid nonempty directory/file/command output. | Return parsed data. |
| `MISSING_MIGRATABLE` | `apps.json` absent on a legacy Bench. | Migrate under the lock; do not equate with a present zero-byte file. |
| `UNKNOWN/UNAVAILABLE` | Permission/I/O error, freeze nonzero/timeout/missing executable, lock timeout. | Raise a typed error and stop the mutating caller. Preserve previously published state. |
| `CORRUPT` | Invalid/zero-byte `apps.json`, undecodable state, malformed transaction intent. | Raise a typed corruption error with path/cause; recover only by an explicit verified rule. |
| `INVARIANT_VIOLATION` | Nonempty valid `apps/` without `frappe`; manifest membership disagrees after recovery. | Abort publication and report the mismatch. |

Suggested exceptions: `BenchStateError`, `BenchStateLockTimeout`, `AppsDiscoveryError`, `AppsStateCorruptError`, `PackageInventoryError`, and `ExcludedAppsReadError`. CLI boundaries should render these once and exit nonzero; library layers must not downgrade them to empty collections.

### 2. Per-Bench lock

- Use one exclusive lock keyed by the canonical absolute Bench path, for example `<bench>/sites/.apps-state.lock`. An advisory OS lock (or a small cross-platform locking dependency) is required; a PID file alone has stale-lock races.
- Acquire with a bounded monotonic timeout. On expiry raise `BenchStateLockTimeout(bench_path, lock_path, timeout)` and exit nonzero. Never continue unlocked and never translate timeout to empty state.
- Acquire **before** enumerating `apps/` or reading `apps.json`, then reload state inside the lock. Holding the lock only around the final writes retains the stale-read/lost-update bug.
- All writers that can change the logical state must share it: app clone/link/install/remove and environment mutation through manifest publication, `BenchApps.sync`, and excluded-app read/modify/write. Refactor nested calls to accept an owned lock token or provide a process-reentrant coordinator; independently reacquiring a non-reentrant OS lock can deadlock.
- Library readers that require a coherent pair should take a shared/exclusive snapshot lock. Atomic replacement alone guarantees a complete single file, not a coherent two-file generation. External readers of `apps.txt` may ignore this lock; that compatibility limitation needs documentation and integration review.
- OS locks are released when a process dies; leaving the lock file on disk is normal. Lock ownership and wait duration should be logged without treating an existing inode as proof that the lock is held.

### 3. Same-directory atomic writes

Implement one internal helper for all three files:

1. Fully validate and serialize the payload **before** opening any destination or temporary file.
2. Create a unique secure temp file in `os.path.dirname(target)` (`mkstemp`/`NamedTemporaryFile(delete=False, dir=...)`), so replacement cannot cross filesystems.
3. Write UTF-8 text, flush, and `os.fsync()` the temp descriptor. Preserve intentional permissions from an existing target where applicable.
4. Call `os.replace(temp, target)` while holding the per-Bench lock.
5. `fsync()` the containing `sites` directory where supported, and remove any uncommitted temp in `finally`.
6. Propagate failures as typed state-write errors; never truncate the old published target first.

Use this for `apps.txt`, `apps.json`, and `excluded_apps.txt`. Deterministically sort non-`frappe` apps only after confirming downstream order expectations; current `os.listdir` order is not a stable contract, while legacy JSON `idx` behavior may make changing it visible.

### 4. Cross-file commit/recovery

A lock plus per-file `os.replace` fixes the demonstrated concurrent writers and partial-file corruption, but not a SIGKILL between replacing `apps.json` and `apps.txt`. For explicit pair consistency:

1. Under the lock, compute both complete payloads from one validated `apps/` snapshot and current JSON state.
2. Durably write a same-directory pending-generation record containing generation ID, both payload hashes (or the small payloads themselves), and intended targets.
3. Atomically replace both targets, `fsync` the directory, then remove the pending record and `fsync` again.
4. Every lock owner checks for a pending generation before reading/publishing. It deterministically finishes or rolls back that generation; it never returns a mixed pair as current.

If a recovery record is rejected as too much scope, document the weaker guarantee: each file is always complete, but the pair can be mixed after process death and must be rebuilt from `apps/` on the next command. Writing JSON first and legacy `apps.txt` last can make `apps.txt` the publication marker, but it is not a transaction for readers that open both files independently.

### 5. Component boundaries

- `AppsStateRepository`: owns discovery validation, parsing, migration, pair publication/recovery, and the lock. It is the only code allowed to open the three state files for writes.
- `AppMutationCoordinator`: owns the same lock across app directory + environment mutation through publication, with explicit rollback/recovery behavior for interrupted installs/removals.
- `PackageInventoryProvider`: runs freeze, checks the actual return code even when stdout exists, parses exact package identities, and returns KNOWN/KNOWN_EMPTY or raises `PackageInventoryError`.
- CLI/application callers: decide presentation and exit status; they must not reinterpret repository/provider failures as empty.

## Commands and exit codes

| Command/probe | Exit | Evidence |
|---|---:|---|
| `pwd; git rev-parse --show-toplevel; git branch --show-current; git rev-parse HEAD; git status --short --branch` | 0 | Correct isolated worktree, requested branch, exact base, initially clean. |
| `rg -n 'os\\.replace|NamedTemporaryFile|mkstemp|flock|filelock|portalocker|fcntl' bench/bench.py bench/app.py` | 1 | No atomic replacement/temp-write/locking primitive in the two writer modules. |
| Verified-temp harness with `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python /private/tmp/r4-state-consistency.793i7g/repro.py` | 0 | Produced the two SIGKILL states, invalid concurrent JSON, missing-`frappe` destructive empty, and F-10/F-13 EMPTY-vs-UNKNOWN equivalence described above. |
| `/.../venv/bin/python /private/tmp/r4-state-consistency.793i7g/exit7.py` | 7 | Command emitted `partial-package-output` and failed. |
| Probe of the same command through `bench.utils.get_cmd_output` | 0 | Returned `'partial-package-output\n'`, proving nonzero-with-output is hidden. |
| `/.../venv/bin/python -m pytest bench/tests/test_utils.py::TestUtils::test_app_states -q` | 0 | Existing happy-path state test passed (`1 passed in 0.15s`). Its transient `sandbox` directory was removed by the test. |

## Unknowns and limits

- No real Bench, production state, network operation, disk-full condition, kernel panic, or physical power-loss behavior was exercised. SIGKILL and concurrent schedules were confined to verified temp directories.
- This repository does not reveal all external Frappe readers of `sites/apps.txt`; whether they can participate in the new lock or recovery protocol requires cross-repository review.
- Cross-platform lock behavior must be selected explicitly because the package declares OS independence and currently has no locking dependency.
- The canonical authority for conflicting but complete `apps/`, `apps.txt`, `apps.json`, and environment package state is not documented. This report recommends validated `apps/` membership as the rebuild source and treats package inventory as independent evidence, but recovery policy is a product/compatibility decision.
- Stable ordering for non-`frappe` apps is not specified. Current filesystem enumeration was visibly non-creation-order in the temp model; changing to sorted output may alter legacy `idx` expectations.
- Package distribution-name to app-name normalization and false substring matches in `app in installed_packages` are adjacent inventory concerns but were not needed to confirm F-10.
