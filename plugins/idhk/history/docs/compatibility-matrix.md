# Security repair compatibility matrix

## 1. Interpretation

This matrix separates observed compatibility from design intent and missing evidence. The status terms are deliberate:

| Status | Meaning |
| --- | --- |
| **VERIFIED** | Exercised successfully at code SHA `f60f9d461ba82d60dc989ada91cee5bfae99d76f`. |
| **COMPILE ONLY** | Production source files compiled under the interpreter; runtime behavior was not exercised. |
| **INTENTIONAL CHANGE** | A stricter or differently typed contract is part of the security repair. |
| **DESIGNED** | The implementation expresses the named platform behavior, but native execution evidence is absent. |
| **PARTIAL** | The named behavior is verified only within the stated slice and a specific remaining gap is still open. |
| **DEFERRED** | The audit identified work that this P0/P1 integration did not implement. |
| **NOT TESTED** | No direct final evidence exists; this must not be restated as compatible. |
| **INSUFFICIENT EVIDENCE** | A causal claim or repair is not admitted. |

Suffixes such as `/ P2`, `natively`, and `gap remains` qualify the base status; they do not upgrade it.

The audited source was `6dbfd026e3cb4ccd26725baba08e1a6f48e81588`; the final code SHA was `f60f9d461ba82d60dc989ada91cee5bfae99d76f`.

## 2. Runtime and platform matrix

| Surface | Status | Final evidence | Compatibility consequence |
| --- | --- | --- | --- |
| CPython 3.14.5 on macOS 26.5.1 arm64 | **VERIFIED** | 498-test explicit suite, focused checks, build, and wheel import smoke passed. | This is the only final end-to-end local runtime/OS combination. |
| CPython 3.11 | **COMPILE ONLY** | Changed production files passed real Python 3.11 `py_compile`. | Syntax success is not a runtime, rollback, subprocess, or lock suite. |
| CPython 3.10 | **NOT TESTED / P2** | No final Python 3.10 interpreter run. | The declared `>=3.10` floor and rollback fallback still require runtime verification. |
| Linux | **NOT TESTED in the final local run** | The workflow targets Ubuntu, but no completed final hosted run is part of this evidence. | Do not infer Linux certification from YAML parsing. |
| Native Windows | **NOT TESTED / P2** | No native Windows execution. | `msvcrt` lock behavior, path/reparse-point behavior, and process semantics remain unverified. |
| Windows atomic publication durability | **DESIGNED, NOT TESTED natively** | [`atomic_write_text`](../bench/utils/files.py) still flushes file data and uses `os.replace`. Directory `fsync` is deliberately skipped on Windows because portable directory handles are unavailable. | Crash durability is intentionally weaker at the directory-metadata barrier on Windows; file flush plus replace is retained. |
| Git 2.50.1 | **VERIFIED** | Local Git-boundary regression tests passed. | This is the only native Git executable version in the final environment. |
| Older Git executables | **NOT TESTED natively** | Tests simulate rejection/compatibility behavior; follow-ups preserve legacy ref handling and `HEAD` upstream lookup. | A real older Git binary matrix remains open. |
| Docker/Compose | **NOT TESTED** | No final daemon-backed integration run. | No container or retained-volume compatibility claim follows. |
| Interactive TTY | **NOT TESTED** | No final TTY integration run. | Interactive subprocess display/terminal behavior remains outside direct evidence. |
| Network, database, Redis, and other services | **NOT TESTED** | Focused tests use controlled local doubles and temporary paths. | Real provider, authentication, timeout, and service behavior remains outside direct evidence. |
| External/dynamic plugins | **NOT TESTED** | No external plugin suite. | Plugin-specific options, positional secrets, and command hooks still require coordinated review. |

## 3. Python API and behavior matrix

| Surface | Status | Contract at `f60f9d4` | Migration note |
| --- | --- | --- | --- |
| `Bench.install(app, branch=None)` | **VERIFIED; signature stable** | Acquires one app-state mutation lease and publishes under it. | Existing high-level callers keep the same arguments. |
| `Bench.uninstall(app, no_backup=False, force=False)` | **VERIFIED; signature stable** | Performs validation, removal, and publication under one lease. | Existing high-level callers keep the same arguments. |
| `BenchApps.append(app)` | **VERIFIED; signature stable** | Self-acquires the mutation lease, delegates to token-aware operations, and syncs. | Preferred compatibility entry point for direct collection append. |
| Low-level `BenchApps.add` and `BenchApps.remove` | **INTENTIONAL CHANGE** | Require a keyword-only active mutation token. | Internal/integration callers must borrow the token from `with bench.apps.mutation() as token:`; they must not reacquire a nested lease. |
| Low-level mutating `App` methods | **INTENTIONAL CHANGE** | Methods such as `get`, `remove`, `uninstall`, `update_app_state`, `get_cached`, and resolved-install helpers require the owning token. `App.install` can self-acquire only when no token is supplied. | Direct low-level integrations must bind the `App` to the same `Bench` and thread the active token. This prevents cross-Bench and cross-generation mutation. |
| `BenchApps.sync` and `update_apps_states` | **INTENTIONAL CHANGE with compatibility wrapper** | Accept an optional token and self-acquire when called at the outer boundary. | Pass the existing token inside a larger mutation; token omission is for a true outer call. |
| App-state errors | **INTENTIONAL CHANGE** | Missing/corrupt/invariant/token/write/unknown-commit states use typed exceptions from [`bench/utils/state.py`](../bench/utils/state.py). | Callers that previously assumed missing, corrupt, and empty were interchangeable must handle the typed failure. |
| Dependency resolution errors | **INTENTIONAL CHANGE** | Transport, authentication, HTTP, parse, and cycle failures use the safe taxonomy in [`bench/exceptions.py`](../bench/exceptions.py). | Failures no longer silently mean “no dependencies”; callers should catch the narrow type they can recover from. |
| Clone/install failure propagation | **PARTIAL; P2 gap remains** | Command and dependency failures propagate safely instead of exposing raw command data or being normalized to success. | A pre-existing P2 path in [`bench/app.py`](../bench/app.py) can still leave clone/install changes outside manifest publication. Do not treat this as fully transactional. |
| Package inventory failure | **DEFERRED / P2** | [`Bench.get_installed_apps`](../bench/bench.py) can still collapse inventory failure to an empty app set. | Empty and unavailable inventory remain indistinguishable at this caller. |
| `run_playbook` return behavior | **VERIFIED; restored** | Compatibility follow-up `ad02cbc` preserves the prior return contract while keeping redacted diagnostics. | No intentional return-value break is claimed. |

## 4. Git, path, and process boundaries

| Surface | Status | Intentional rule | Compatibility consequence |
| --- | --- | --- | --- |
| Git URL parsing | **INTENTIONAL CHANGE; focused matrix VERIFIED** | Repository identity is parsed once into structured components; ambiguous authorities and unsafe forms fail closed. | Inputs that depended on delimiter accidents may now be rejected. Supported SCP/SSH/port/IPv6/dotted-repository cases are covered by focused tests, not every possible URL grammar. |
| Git ref execution | **INTENTIONAL CHANGE; VERIFIED** | Refs remain literal argv values and are verified as commits without shell reinterpretation. | Shell syntax is no longer accepted as ref syntax. Follow-ups `5355170` and `f520a80` preserve older Git ref behavior and `HEAD` upstream lookup. |
| Bench/app paths | **INTENTIONAL CHANGE; VERIFIED for P0/P1 paths** | Mutations are anchored to the bound canonical Bench, revalidated immediately before the sink, and reject unsafe path identity changes. | Symlink- or cwd-dependent integrations may fail closed instead of mutating a different tree. |
| Broad path-with-spaces migration | **DEFERRED / P2** | The structured runner and P0/P1 sinks use argv, but the full audit caller set and cron shell contract were not migrated. | Do not claim every Bench command supports spaced paths. |
| Process environment | **INTENTIONAL CHANGE; VERIFIED in the structured runner** | Caller overrides win over parent values and the caller mapping is not mutated. | Code that depended on reversed precedence must update. The public empty-mapping policy remains a compatibility consideration. |
| Display/logging failures | **INTENTIONAL CHANGE; VERIFIED** | Command displays and exceptions are redacted, control characters escaped, and ambiguous secret-bearing values fail closed. | Exact raw exception/log strings are not a stable interface and must not be used to recover credentials or command payloads. |
| Root-command classification | **DEFERRED / P2** | CLI redaction was repaired; the separate raw-argument root-policy finding remains deferred. | No claim is made that every option/alias/plugin command is correctly classified. |
| Site-name validation | **DEFERRED / P2** | Generic safe-path primitives landed, but the full Bench/Frappe site-selector policy did not. | Forwarded downstream effect remains partially confirmed and untested. |
| Exact installed-app matching | **DEFERRED / P2** | The full distribution-name mapping repair did not land. | Prefix/path aliases and folder-to-distribution identity remain policy work. |

## 5. Easy Install and packaging

| Surface | Status | Final behavior | Boundary |
| --- | --- | --- | --- |
| Easy Install site creation | **INTENTIONAL CHANGE; VERIFIED** | A failed child site-creation command is redacted and terminates setup with a nonzero status. | Automation that previously continued after site failure must now treat the nonzero result as authoritative. |
| Easy Install child output | **INTENTIONAL CHANGE; VERIFIED** | Sensitive child output is discarded at the boundary and failure text is generated from safe data. | Raw child stderr/stdout is no longer available through this failure path. |
| Offline sdist/wheel | **VERIFIED** | Both artifacts built; the wheel imports `bench`, `bench.cli`, `bench.utils.files`, and `bench.utils.state` from inside the wheel. | See [test evidence](test-evidence.md) for hashes. |
| F-18 asset-upgrade report | **INSUFFICIENT EVIDENCE; no fix** | No asset, workflow, image, volume, cache, proxy, or Compose upgrade change was made for F-18. | A Bench compatibility claim is prohibited until a pinned A-to-B reproduction identifies the first-bad owner. |

## 6. F-17 Click/topology boundary

F-17 is not a general Click runtime failure. Bench help, version, and completions worked in the isolated Click 8.2.1 probe. The confirmed evidence is only a same-environment resolver conflict against immutable dependency snapshots:

| Snapshot | Declared Click range at audit time | Status with Bench `Click~=8.2.0` |
| --- | --- | --- |
| Frappe v15 `a3d8090ba80cb91d3ed72ea90bec67df201db5c1` | `~=8.2.0` | Constraint ranges overlap; combined installation was **NOT TESTED**, so this is not a compatibility certification. |
| Frappe v16 `f33ac3f00ab818e21b25ddbec93efb653fd9aa1b` | `~=8.3.1` | **Pinned-snapshot resolver incompatibility** in one environment. |
| Frappe develop `bab93dcf1338aaa7023f0ad365e6834e393ffdde` | `~=8.4.1` | **Pinned-snapshot resolver incompatibility** in one environment. |

No dependency range was changed. Supported co-installation versus isolated environments remains a policy decision. Moving branch names, future snapshots, and untested environments must not be generalized from this evidence.

## 7. Disclosure and release boundary

F-01 through F-04 require private maintainer coordination before public patch detail. At the time of this final record:

- no security report was sent;
- no public push or pull request was made;
- no real secret or copyable exploit payload is included in these documents;
- authorization and maintainer coordination remain required before any release or public PR.

See the [security fix matrix](security-fix-matrix.md) for finding status and the [rollback guide](rollback-guide.md) for staged reversal.
