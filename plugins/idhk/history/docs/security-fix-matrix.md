# Security fix matrix

## 1. Authority, baseline, and admission rules

This matrix converges the six read-only investigations in `reports/` into an implementation admission and ownership plan. It is not a new vulnerability report and does not broaden any report's evidence.

> **Final-status note:** Sections 1 through 9 preserve the audit-time admission plan. Sections 10 through 12 record the final implementation disposition at code SHA `f60f9d461ba82d60dc989ada91cee5bfae99d76f` and control when a historical plan row differs from the completed P0/P1 integration.

| Item | Pinned value |
| --- | --- |
| Audited production source (`BASE`) | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| Audit integration baseline | `f81fe6f853a6af6e6ff2789032dfd9cc95686401` |
| Source-equivalence check | `BASE..f81fe6f` changes only `reports/R1` through `R6`; `bench/`, `easy-install.py`, `pyproject.toml`, and `.github/workflows/` are unchanged |
| Evidence inputs | `reports/R1-process-boundary.md` through `reports/R6-easy-install-assets.md`, each read in full |
| Matrix scope | F-01 through F-18 only |

Admission rules are deliberately asymmetric:

1. P0 is admitted only with a source-certain unsafe boundary or a safe reproduction. F-01 through F-04 meet that bar.
2. P1 is admitted only with a safe reproduction or an explicit wrong call chain. F-05 through F-08 meet that bar. F-18 does not.
3. P2/P3 work is later-batch and non-blocking. A lower-priority finding may contribute tests or an interface invariant to a P0/P1 foundation, but that does not admit its full call-site migration.
4. `CONFIRMED`, `PARTIALLY CONFIRMED`, `CONDITIONAL`, and `INSUFFICIENT EVIDENCE` retain the meanings used by the source report. A priority never upgrades weak evidence.
5. F-18's evidence/admission gate is `CLOSED` unless a future R6-quality investigation changes its status to `CONFIRMED`. Confirmation opens owner routing, not automatically a Bench patch: Bench implementation remains closed unless the first-bad step is Bench-owned; an externally owned first-bad step routes to that repository.

Gate codes used below:

| Gate | Requirement |
| --- | --- |
| `G-E` | Evidence threshold above is met at `BASE`; the BASE regression must fail before the repair and pass after it. |
| `G-D` | Required private maintainer disclosure/coordination is complete before public patch detail. |
| `G-I` | Referenced shared interface is merged and its contract tests pass. |
| `G-P` | **POLICY REQUIRED:** the row's unresolved product/platform policy is decided and recorded. |
| `G-X` | Cross-owner adapters are merged in the dependency order in section 7. |
| `CLOSED` | No production implementation is admitted. Diagnostic evidence only. |

## 2. Root-cause convergence

The following are shared causes or interfaces. They should produce shared primitives and conformance tests, not one oversized patch.

| Converged seam | Findings | What is genuinely shared | What must remain separate |
| --- | --- | --- | --- |
| `IF-PROC` structured process execution | F-01, F-09, F-12; parts of F-04 and F-10 | List argv, `shell=False`, immutable caller env with caller-over-parent precedence, checked return codes, redacted display/exception values | F-01's Git sinks, F-04's disclosure/logging closure, F-10's package-state semantics, F-12's broad migration, and cron's true shell quoting have separate acceptance gates |
| `IF-PATH` anchored destructive paths | F-02, F-03, F-06; later consumer F-15 | Canonical root identity, basename-only children, containment, symlink policy, immediate pre-mutation revalidation | Bench drop, init rollback ownership, app removal, and site-name validation remain separate flows |
| `IF-STATE` coherent Bench state | F-05; later consumer F-13 | Per-Bench lock, reload-under-lock, typed unavailable/corrupt/invariant states, same-directory durable replacement; one outer `AppsStateRepository.mutation()` context returns an ownership token that publication methods accept without reacquiring the lock | `apps.txt`/`apps.json` pair recovery and `excluded_apps.txt` fail-closed semantics are different behaviors |
| `IF-PKG` package inventory | F-10 and F-16 | Checked freeze execution and parsed distribution records | F-10 is UNKNOWN-versus-empty; F-16 is exact normalized identity. Passing one does not close the other |
| `IF-GIT` structured Git identity | F-08 and F-14; consumed by F-01/F-07 | Structured URL metadata and typed ref metadata | URL grammar, dependency graph resolution, shell removal, and immutable-ref update policy are distinct defects |
| `IF-CLI` parsed Click command policy | F-11; compatibility evidence from F-17 | One parsed command identity shared by privilege checks and aliases | F-11 is a reproduced runtime decision bug. F-17 had no runtime defect reproduced in the isolated Click 8.2.1 probe; its confirmed evidence is the separate snapshot-scoped resolver conflict |
| `IF-REDACT` display-only secret handling | F-04 in Bench and Easy Install | Shared behavior and test vectors for long options, `=`, URL userinfo/query, env assignments, positional secrets, and control characters | `easy-install.py` must remain standalone; it may share the contract but must not assume the `bench` package is importable |

### Unsupported or duplicate claims removed

| Candidate claim | Matrix disposition |
| --- | --- |
| Production `os.system` use | Removed: R1 found zero executable production calls. |
| Repository URLs directly reaching `shell=True` | Removed: not reproduced. Their unquoted string-token issue remains under F-12, and URL parsing remains F-08. |
| Restore/backup file arguments passing through `exec_cmd(str)` | Removed: the Frappe forwarding route uses list/tuple argv. Cron command quoting remains an F-12 subcase. |
| Every filesystem mutation listed by R2 is a confirmed finding | Removed: only F-02, F-03, F-06, and the Bench-owned part of F-15 were admitted. Adjacent inventory entries require separate evidence. |
| `remote-urls` explicit output is automatically F-04 | Removed: it is an explicit display command and needs a separate product decision. |
| Click 8.2.1 crashes Bench | Removed: R5 reproduced successful Bench help, version, and completions. |
| Current/future Frappe branches conflict with Bench | Removed: F-17 evidence is limited to the immutable Frappe snapshots recorded by R5 and only to same-environment co-installation. |
| Any historical BuildKit, volume, cache, or proxy issue caused F-18 | Removed: R6 lists these only as diagnostic comparators and did not localize the issue's first-bad step. |

## 3. Implementation admission table

| Finding | Priority | Evidence admission | Implementation admission | Batch | Required gates before merge |
| --- | ---: | --- | --- | --- | --- |
| F-01 | P0 | `CONFIRMED`; source-certain `shell=True` sinks plus safe source-to-sink marker | **Admit** | P0 | `G-E`, `G-D`, `G-I`, `G-X` |
| F-02 | P0 | `CONFIRMED`; wrong-cwd classification and delete dispatch safely reproduced | **Admit** | P0 | `G-E`, `G-D`, `G-I`, `G-P` for root/symlink policy |
| F-03 | P0 | `CONFIRMED`; pre-existing sentinel deletion safely reproduced under a temporary root | **Admit immediate whole-root-loss closure** | P0 | `G-E`, `G-D`, `G-I`; full journal/staging work also needs `G-P` |
| F-04 | P0 | `CONFIRMED`; temporary log persistence and mocked exception/display sinks | **Admit; close only when Bench and Easy Install sinks pass** | P0 | `G-E`, `G-D`, `G-I`, `G-X` |
| F-05 | P1 | `CONFIRMED`; real temp SIGKILL and concurrent-writer schedules | **Admit** | P1 | `G-E`, `G-I`, `G-P` for lock/recovery backend, `G-X` |
| F-06 | P1 | `CONFIRMED`; two-Bench wrong-target delete/archive safely reproduced | **Admit** | P1 | `G-E`, `G-I`, `G-P` for symlink/archive policy |
| F-07 | P1 | `CONFIRMED`; deterministic graph and transport/error matrices | **Admit** | P1 | `G-E`, `G-I`, `G-P` for no-dependency/error and cycle policy |
| F-08 | P1 | `CONFIRMED`; valid URL compatibility matrix | **Admit** | P1 | `G-E`, `G-I`, `G-P` for untested URL forms, `G-X` |
| F-09 | P2 | `CONFIRMED`; safe child-process reproduction | **Foundation-only now**: make `IF-PROC` semantics correct; otherwise later-batch | Foundation/P2 | `G-E`, `G-I` |
| F-10 | P2 | `CONFIRMED`; failure/empty equivalence and nonzero-with-output reproduced | **Foundation contract only now**; caller migration remains later-batch | Foundation/P2 | `G-E`, `G-I`; full closure later |
| F-11 | P2 | `CONFIRMED`; token-index and privilege-action matrix | **Defer**; non-blocking on P0/P1 | P2 | `G-E`, `G-P` for parsed-command hook and impact review |
| F-12 | P2 | `CONFIRMED`; safe spaced-path reproduction | **Foundation and P0/P1 sink migrations only now**; complete caller/cron migration is later-batch | Foundation/P2 | `G-E`, `G-I`; full closure later |
| F-13 | P2 | `CONFIRMED`; missing/read-error equivalence reproduced | **Reuse `IF-STATE` only now**; behavior change remains later-batch | Foundation/P2 | `G-E`, `G-I`; full closure later |
| F-14 | P2 | `CONFIRMED`; temporary branch/tag/commit matrix | **Defer**; non-blocking on P0/P1 | P2 | `G-E`, `G-P` for immutable-pin policy/schema migration |
| F-15 | P2 | Bench-native `CONFIRMED`; forwarded Frappe effect `PARTIALLY CONFIRMED` | **Reuse `IF-PATH` only now**; site enforcement remains later-batch | Foundation/P2 | `G-E`, `G-P`; downstream claims remain partial |
| F-16 | P2 | `CONFIRMED`; exact normalization matrix | **Defer**; non-blocking on P0/P1 | P2 | `G-E`, `G-P` for folder-to-distribution identity |
| F-17 | P3 | `NOT CONFIRMED` as an unconditional runtime defect; `CONFIRMED` as a conditional hard resolver incompatibility for pinned snapshots in one environment | **Policy/CI only; no dependency edit admitted yet** | P3 | `G-P` for supported installation topology |
| F-18 | P1 pending confirmation | `INSUFFICIENT EVIDENCE`; no unique first-bad step | **CLOSED** | None | Evidence gate: pinned A/B provenance, two reproductions, adjacent-layer first-bad, BASE persistence, and owner identification; then route by owner |

## 4. Evidence and impact matrix

| ID | Trigger at `BASE` | User/system impact | Disclosure status | Unresolved policy (**POLICY REQUIRED**) or evidence |
| --- | --- | --- | --- | --- |
| F-01 | CLI/local Git/`apps.json` ref reaches string `shell=True` Git calls in `get_upstream_version`, `BenchApps.update_apps_states`, or `install_resolved_deps` | Shell re-interpretation of external repository metadata; command-execution boundary | **Private maintainer disclosure before public patch detail** | Keep a compatibility period for public `exec_cmd(str)`/`Base.run(str)`; do not treat Git validation or `--` as an argv boundary |
| F-02 | `bench drop PATH` runs outside the target; `Bench.sites` checks `sites/...` under cwd, returns empty, then `BenchTearDown.dirs` recursively deletes raw `Bench.name` | Non-empty Bench can be deleted; teardown begins without sink-level identity/non-empty recheck | **Private maintainer disclosure before public patch detail** | Accepted Bench-root spellings; leaf/ancestor symlink policy; descriptor-relative revalidation on supported platforms |
| F-03 | `init --ignore-exist` fails, rollback is confirmed, and target already existed | Pre-existing empty/non-empty root and files are deleted; original failure is swallowed and exit can be 0 | **Private maintainer disclosure before public patch detail** | Immediate fix must preserve any pre-existing root and exit nonzero; choose staging versus a durable rollback journal for complete cleanup |
| F-04 | Raw CLI/internal/playbook/Easy Install argv reaches info/debug/warning, terminal output, `CalledProcessError`, or traceback rendering | Credentials or authenticated URL parts persist in `bench.log`/`easy-install.log` or terminal output | **Private maintainer disclosure before public patch detail** | Dynamic plugin options/positionals and ambiguous short flags; log/exception compatibility; whether explicit `remote-urls` output changes |
| F-05 | Interrupted or concurrent `BenchApps.sync()` opens published manifests with `"w"` without a shared lock | Zero-byte, invalid, lost-update, or cross-generation `apps.txt`/`apps.json`; app directory and manifests disagree | Coordinated reliability fix; avoid publishing destructive scheduling detail before repair | Cross-platform lock backend, pair recovery protocol, canonical authority, non-`frappe` ordering, external readers |
| F-06 | `App` is bound to Bench A while cwd is Bench B; `App.remove()` constructs cwd-relative active/archive paths | Bench B's same-named app is deleted/archived while Bench A remains unchanged | Standard coordinated fix | Leaf-symlink unlink policy, ancestor-symlink rejection, archive collision/identity behavior |
| F-07 | Dependency discovery gets auth/transport/parse failure, a graph cycle, or a shared dependency | Failure becomes “no dependencies,” a cycle reaches `RecursionError`, or shared nodes are repeated/misordered | Standard coordinated fix | Self-cycle diagnostic, authoritative “no dependencies” representation, provider/auth/timeout behavior |
| F-08 | Valid SCP/SSH/IPv6/port/dotted-repository URL is split by colon/slash/first dot | Wrong host/org/repo/app metadata, checkout-directory mismatch, or parser exception | Standard coordinated fix | Nested namespace, query/fragment, percent encoding, IPv6 zone, trailing slash, Windows/local-path policy |
| F-09 | Caller passes a non-empty env mapping with a key also in `os.environ` | Parent overwrites caller, input mapping is mutated; `{}` has a different “clear environment” meaning | Standard later-batch fix; safe to include in shared runner foundation | Define `{}` as no overrides versus an intentionally empty environment; document compatibility |
| F-10 | Freeze raises, returns nonzero with stdout, or is genuinely empty | UNKNOWN becomes empty and automatic dev-dependency installation silently selects zero apps | Standard later-batch fix | Typed result versus exception-only API; safe diagnostic fields and caller propagation |
| F-11 | Global options shift fixed `sys.argv` positions, wrong parent has a privileged leaf, or substring membership matches `install` | Non-root checks can be skipped; a root process can be incorrectly retained instead of dropped | Later-batch; avoid operational privilege-bypass recipes | Parsed Click hook using public API, dynamic Frappe canonical names, alias/help semantics, C1 severity review |
| F-12 | Bench/Python/app/local-repo path with spaces passes through a string command; cron consumes unquoted path tokens | Arguments split and commands fail; `get_cmd_output(shell=True)` and cron also create a shell interpretation boundary | Standard later-batch fix | Public string API deprecation, Windows behavior, and separate POSIX cron quoting/wrapper design |
| F-13 | Optional exclusion file is unreadable/corrupt or concurrent updates race | Failure becomes “exclude nothing,” allowing all pulls; read/modify/write can lose or overwrite intent | Standard later-batch fix | Only missing means empty; decide blank normalization, fail-closed caller behavior, and lock scope |
| F-14 | Core/custom repo is tag-detached or commit-detached during update | Core ref validation aborts after `patches.run` but before backup/pull; a custom app may abort after maintenance/backup/earlier pulls or an unshallow fetch; persisted state loses requested ref kind | Standard later-batch fix | Skip immutable pins versus explicit switch/refresh; state schema migration and diagnostics |
| F-15 | Bench-native config receives absolute/parent/nested/trailing-slash/symlink site value; Frappe forwarding passes raw selector | Bench-native helpers can write outside the intended direct site directory; downstream Frappe impact is unknown | Later-batch; do not overstate downstream effect | In-root site symlink compatibility; exact `all` exception; where forwarded dynamic commands validate |
| F-16 | App folder is compared as a substring of raw `pip freeze` output | False-positive/false-negative installed app selection; wrong dev-dependency work set | Standard later-batch fix | Folder name may differ arbitrarily from declared Python distribution name |
| F-17 | Bench and a pinned Frappe v16/develop snapshot are installed into one Python environment; the separate isolated-runtime probe used Click 8.2.1 | A conforming resolver has no Click version intersection; no Bench runtime error was reproduced in the tested isolated Click 8.2.1 environment | Public compatibility policy; cite immutable snapshots, not mutable branch claims | Is co-installation supported? Which Frappe branches/SHAs? If isolated, document/test isolation; if co-installed, choose/test a common Click range |
| F-18 | No BASE trigger was established; the public issue reports an upgrade attempt using mutable image/tag references followed by missing assets | User-visible site loses styling/assets, but the responsible layer and BASE persistence are unknown | Existing public issue; publish no causal attribution without evidence | **EVIDENCE REQUIRED:** all R6 unknowns—pinned inputs/images, manifest/file/cache/HTML parity, direct/public HTTP boundary, and unique first-bad owner |

F-17's external evidence is snapshot-specific: Frappe v15 `a3d8090ba80cb91d3ed72ea90bec67df201db5c1` declared Click `~=8.2.0`, v16 `f33ac3f00ab818e21b25ddbec93efb653fd9aa1b` declared `~=8.3.1`, and develop `bab93dcf1338aaa7023f0ad365e6834e393ffdde` declared `~=8.4.1`. Only the latter two are disjoint from Bench's `~=8.2.0`, and only under same-environment co-installation.

## 5. Repair routing matrix

Paths marked “new” are proposed locations and remain owned by the named interface owner. They are not permission to build unrelated framework code.

| ID | Exact production repair files/symbols | Exact regression files | Shared dependency | Implementation owner |
| --- | --- | --- | --- | --- |
| F-01 | `bench/utils/process.py` (new); `bench/utils/__init__.py::{exec_cmd,get_cmd_output}` compatibility; `bench/utils/app.py::get_upstream_version`; `bench/bench.py::BenchApps.update_apps_states`; `bench/app.py::install_resolved_deps` | `bench/tests/test_process_runner.py`; `bench/tests/test_bench_git_boundaries.py`; `bench/tests/test_app_git_boundaries.py` | `IF-PROC`; later `IF-GIT` | I0 contract; I2 `bench.py` sink; I4 app/Git sinks |
| F-02 | `bench/utils/paths.py` (new); `bench/bench.py::{Bench.__init__,Bench.sites,Bench.drop,BenchTearDown.dirs}` | `bench/tests/test_bench_paths.py` | `IF-PATH` | I2, consuming I0 path primitive |
| F-03 | `bench/utils/paths.py` (new); `bench/commands/make.py::init`; `bench/utils/system.py::init` only if the chosen journal/staging design requires stage instrumentation | `bench/tests/test_init_rollback.py` | `IF-PATH` | I3; I0 owns the primitive |
| F-04 | `bench/utils/process.py` (new); `bench/utils/__init__.py::{exec_cmd,run_playbook,is_valid_frappe_branch}`; `bench/exceptions.py::CommandFailedError`; `bench/cli.py::{cli,execute_cmd,setup_exception_handler}`; `easy-install.py::create_site` plus a local standalone display helper | `bench/tests/test_process_runner.py`; `bench/tests/test_cli_security.py`; `bench/tests/test_easy_install.py` | `IF-PROC`, `IF-REDACT`; Easy Install shares contract vectors, not a runtime import | I0 shared runner/errors; I1 CLI; I7 Easy Install; I0 coordinates closure |
| F-05 | `bench/utils/state.py::AppsStateRepository.mutation` (new outer context/token contract); `bench/bench.py::{BenchApps.__init__,set_states,initialize_apps,sync,update_apps_states}`; `bench/app.py` app mutation-to-publication adapters that pass the token; `pyproject.toml` only if the approved lock backend adds a dependency | `bench/tests/test_state_consistency.py`; `bench/tests/test_app_state_locking.py` | `IF-STATE`; packaging decision from I8 if needed | I2 repository/lock/token contract; I4 mutation adapters; I8 packaging-only patch |
| F-06 | `bench/utils/paths.py` (new); `bench/app.py::App.remove` | `bench/tests/test_app_paths.py` | `IF-PATH` | I4, consuming I0 path primitive |
| F-07 | `bench/app.py::{App._get_dependencies,make_resolution_plan,install_resolved_deps}`; `bench/utils/app.py::{get_required_deps,required_apps_from_hooks}`; typed errors in `bench/exceptions.py` via I0 | `bench/tests/test_dependency_resolution.py` | `IF-GIT` transport identity; typed error contract | I4; I0 alone edits `bench/exceptions.py` |
| F-08 | `bench/utils/git.py` (new); `bench/utils/__init__.py::is_git_url` compatibility delegate; `bench/app.py::{AppMeta.setup_details,AppMeta.__setup_details_from_git,AppMeta.url}` | `bench/tests/test_git_urls.py` | `IF-GIT` | I0 owns shared parser/delegate; I4 owns `AppMeta` consumer |
| F-09 | `bench/utils/process.py`; `bench/utils/__init__.py::exec_cmd` compatibility | `bench/tests/test_process_runner.py` | `IF-PROC` | I0 |
| F-10 | `bench/utils/process.py`; `bench/utils/__init__.py::get_cmd_output` compatibility; `bench/bench.py::Bench.get_installed_apps`; `bench/utils/bench.py::install_python_dev_dependencies`; typed errors in `bench/exceptions.py` | `bench/tests/test_package_inventory.py`; `bench/tests/test_process_runner.py` | `IF-PROC`, `IF-PKG` | I0 checked-output/error contract; I2 package consumers |
| F-11 | `bench/cli.py::{cli,cmd_requires_root,check_uid,change_uid}`; `bench/utils/cli.py::MultiCommandGroup` policy hook | `bench/tests/test_cli_permissions.py` | `IF-CLI`; F-17 policy informs supported Click APIs but does not block the current-range fix | I1 |
| F-12 | Exact `ARGV-MIGRATION-SET` in section 5.1; cron consumers remain a distinct quoting/wrapper change | `bench/tests/test_process_runner.py`; `bench/tests/test_command_argv.py`; owner-specific boundary tests from F-01/F-04 | `IF-PROC` | I5 coordinates; I0/I1/I2/I4/I6 retain exclusive ownership of their files |
| F-13 | `bench/utils/state.py`; `bench/bench.py::Bench.excluded_apps`; `bench/app.py::{get_excluded_apps,add_to_excluded_apps_txt,write_excluded_apps_txt,remove_from_excluded_apps_txt,pull_apps}` | `bench/tests/test_excluded_apps.py` | `IF-STATE` | I2 state API; I4 app consumers |
| F-14 | `bench/utils/git.py`; `bench/utils/app.py::{get_current_branch,new typed-ref inspection}`; `bench/app.py::{AppMeta._setup_details_from_mounted_disk,pull_apps}`; `bench/bench.py::BenchApps.update_apps_states`; `bench/utils/bench.py::{update,validate_branch}` | `bench/tests/test_git_refs.py`; `bench/tests/test_bench_git_ref_state.py` | `IF-GIT`, `IF-STATE` | I0 typed-ref primitive; I4 ref/update consumers; I2 persisted state and core preflight |
| F-15 | `bench/utils/paths.py`; `bench/config/site_config.py` all filesystem-site helpers; `bench/config/lets_encrypt.py::setup_letsencrypt`; site entry symbols in `bench/commands/utils.py` and `bench/commands/setup.py`; `bench/cli.py::frappe_cmd` forwarding hook | `bench/tests/test_site_paths.py`; `bench/tests/test_letsencrypt.py`; `bench/tests/test_cli_site_validation.py` | `IF-PATH`, `IF-CLI` | I6 site contract/callers; I1 alone edits `bench/cli.py` |
| F-16 | `bench/bench.py::Bench.get_installed_apps`; `bench/utils/bench.py::install_python_dev_dependencies`; `bench/utils/app.py::get_app_name` only if the chosen declared-distribution mapping needs it | `bench/tests/test_package_inventory.py` | `IF-PKG` | I2; any `bench/utils/app.py` adapter is supplied by I4 after policy |
| F-17 | **No production file admitted.** Policy artifact: `docs/installation.md`. Policy-dependent code candidates: `pyproject.toml`; `.github/workflows/ci.yml`; `bench/utils/cli.py` only if the widened-version matrix proves a real incompatibility | `bench/tests/test_click_compat.py`; `.github/workflows/ci.yml` resolver/runtime matrix | `IF-CLI`; supported-topology decision | I8 documentation/packaging/CI; I1 only for a proven CLI adaptation |
| F-18 | **None while gate is closed.** If and only if the first-bad is Bench-owned orchestration: `easy-install.py`; otherwise route to the identified external repository | No test admitted now. Gate-opening regression seam: `.github/workflows/easy-install.yml` A-to-B retained-volume artifact/HTTP parity job | None until first-bad ownership exists | I7 diagnostic custodian; implementation owner intentionally unassigned |

### 5.1 Exact `ARGV-MIGRATION-SET` for F-12

The complete later-batch scope confirmed by R1 is:

- I0-owned: `bench/utils/__init__.py`.
- I1-owned: `bench/cli.py`.
- I2-owned: `bench/bench.py`, `bench/utils/bench.py`.
- I4-owned: `bench/app.py`, `bench/utils/app.py`.
- I6-owned: `bench/config/lets_encrypt.py`.
- I5-owned remaining call sites: `bench/commands/completions.py`, `bench/commands/setup.py` process-execution symbols, `bench/config/production_setup.py`, `bench/config/systemd.py`, `bench/patches/v5/fix_user_permissions.py`, and `bench/utils/system.py` non-init process-execution symbols.

`bench/bench.py::BenchSetup.backups` and `bench/utils/bench.py::remove_backups_crontab` generate commands for a real cron shell. They must use a reviewed shell-token quoting or wrapper contract and must not be falsely represented as single-process argv execution.

## 6. BASE source cross-check ledger

Every production function named by a finding was resolved with `git show`/`git grep` against `BASE`, not against an unpinned working tree.

| ID | Verified `BASE` production anchors | Cross-check result |
| --- | --- | --- |
| F-01 | `bench/utils/app.py:141-166 get_upstream_version`; `bench/bench.py:192-262 BenchApps.update_apps_states`; `bench/app.py:792-859 install_resolved_deps` | Dynamic refs/remotes are interpolated into `shell=True` strings exactly as reported. |
| F-02 | `bench/bench.py:97-102 Bench.sites`, `115-117 Bench.drop`, `554-562 BenchTearDown`; `bench/commands/make.py:111-125 drop` | Site listing mixes target and cwd; sink uses raw Bench name with no second check. |
| F-03 | `bench/commands/make.py:48-108 init`; `bench/utils/system.py:24-109 init`; `bench/bench.py:343-348 BenchSetup.dirs` | Existing-root ownership is not recorded; confirmed rollback calls `rmtree(path)` and does not re-raise. |
| F-04 | `bench/cli.py:47-81,130-132,247-267`; `bench/utils/__init__.py:87-111,179-194,208-230,353-370`; `easy-install.py:16-21,603-640` | Raw values reach persistent/display/exception sinks; no common redactor exists. |
| F-05 | `bench/bench.py:177-292 BenchApps`; `bench/app.py:935-966 install_app` and mutation flows | Published files are directly truncated/written without a shared lock or replacement protocol. |
| F-06 | `bench/bench.py:126-139,323-326`; `bench/app.py:208-229 App.remove` | Bound Bench is passed but removal and archive paths are cwd-relative. |
| F-07 | `bench/app.py:277-290,608-625,659-753,792-859`; `bench/utils/app.py:183-212` | Blanket error-to-empty and frame-local recursion/order are present. |
| F-08 | `bench/utils/__init__.py:496-499 is_git_url`; `bench/app.py:82-85,103-164 AppMeta` | Recognition and metadata parsing use regex/delimiter/first-dot logic as reported. |
| F-09 | `bench/utils/__init__.py:179-194 exec_cmd` | `env.update(os.environ.copy())` overwrites caller values and mutates the supplied mapping. |
| F-10 | `bench/bench.py:160-174 Bench.get_installed_apps`; `bench/utils/__init__.py:259-270 get_cmd_output`; `bench/utils/bench.py:80-116 install_python_dev_dependencies` | Exceptions and failed-output cases can become ordinary empty/partial inventory. |
| F-11 | `bench/cli.py:65-189`; `bench/utils/__init__.py:578-613 get_cmd_from_sysargv`; `bench/utils/cli.py:17-36 MultiCommandGroup` | Privilege policy reads fixed raw token positions and contains the string-membership error; parsed identity is unused. |
| F-12 | `bench/utils/__init__.py:179-194,259-270,431-451`; `bench/bench.py:48-50` plus the exact section 5.1 caller set | String splitting and shell helpers receive unquoted dynamic paths; cron is a separate real shell boundary. |
| F-13 | `bench/bench.py:88-94 Bench.excluded_apps`; `bench/app.py:628-656` and `982-1015 pull_apps` | Broad catches map read errors to empty; writes are direct unlocked read/modify/write. |
| F-14 | `bench/app.py:117-129,977-1050`; `bench/utils/app.py:176-180`; `bench/bench.py:230-255`; `bench/utils/bench.py:442-515,667-694` | Detached refs fail symbolic-branch paths and lose tag/commit kind in state. |
| F-15 | `bench/config/site_config.py:7-24,51-117`; `bench/config/lets_encrypt.py:18-23`; `bench/cli.py:198-201`; site commands in `bench/commands/utils.py:44-77` and `bench/commands/setup.py:158-182,326-374` | Raw site components are joined or forwarded; only some callers perform the cwd-broken membership check. |
| F-16 | `bench/bench.py:160-174`; `bench/utils/bench.py:80-94`; `bench/utils/app.py:243-284 get_app_name` | Raw substring matching is present; arbitrary folder/distribution aliases remain unresolved. |
| F-17 | `pyproject.toml:21-31`; `bench/utils/cli.py:1-35` | Bench pins Click `~=8.2.0` and imports a private Click helper; no BASE runtime failure follows from those lines alone. |
| F-18 | `easy-install.py:46-57,147-175,193-210,235-442,496-515,841-889,932-939`; `.github/workflows/easy-install.yml:29-37` | Orchestration gaps and CI omissions exist, but they do not identify the reported upgrade's first-bad asset layer. |

## 7. Exclusive ownership and dependency order

### 7.1 Mutually exclusive scopes

| Owner | Exclusive production scope | Ordered responsibilities |
| --- | --- | --- |
| I0 — shared boundaries | `bench/utils/__init__.py`, `bench/utils/process.py` (new), `bench/utils/paths.py` (new), `bench/utils/git.py` (new), `bench/exceptions.py` | Land `IF-PROC`, `IF-PATH`, redaction/error contracts, and the `is_git_url` compatibility delegate. F-09 semantics are part of the runner foundation. Later compatibility changes to `get_cmd_output`/string wrappers remain I0-only. |
| I1 — CLI policy | `bench/cli.py`, `bench/utils/cli.py` | F-04 CLI sinks first; F-11 later; F-15 forwarding hook only after I6 supplies the validator contract. No other owner edits these files. |
| I2 — Bench/state | `bench/bench.py`, `bench/utils/bench.py`, `bench/utils/state.py` (new) | F-01 Bench sink and F-02 first; F-05 repository/lock next. Freeze the outer mutation context/token contract before I4 starts its adapters. F-10/F-12/F-14/F-16 consumers are later unless explicitly needed by the landed foundation. |
| I3 — init rollback | `bench/commands/make.py`; `bench/utils/system.py::init` only | F-03 immediate preservation/nonzero fix, then any approved journal/staging extension. I5 owns other `bench/utils/system.py` process-call symbols later. |
| I4 — app/Git consumers | `bench/app.py`, `bench/utils/app.py` | F-01 app sinks first; after I2 freezes the mutation-token contract, F-05 adapters; then F-06, F-07, and F-08 consumers. F-13/F-14/F-16 adapters and F-12 migrations in these files are later and sequential. No parallel branch edits either file. |
| I5 — residual argv migration | Only the I5-owned files/symbols in section 5.1 | Full F-12 later-batch migration after I0/I1/I2/I4/I6 tips merge; never edits their exclusive files. |
| I6 — site boundary | `bench/config/site_config.py`, `bench/config/lets_encrypt.py`; site-command symbols in `bench/commands/utils.py` and `bench/commands/setup.py` | F-15 later. Also owns the F-12 argv conversion inside `bench/config/lets_encrypt.py`; I1 alone supplies the CLI forwarding adapter. |
| I7 — Easy Install | `easy-install.py`, `.github/workflows/easy-install.yml` | F-04 standalone redaction now. F-18 remains diagnostic-only and cannot share the F-04 patch as an excuse for asset changes. |
| I8 — packaging/compatibility | `pyproject.toml`, `.github/workflows/ci.yml`, `bench/tests/test_click_compat.py`, `docs/installation.md` for the F-17 topology statement | Any approved F-05 lock dependency is a separate packaging commit; F-17 Click/topology changes are later policy commits. No app/CLI owner edits `pyproject.toml`. |

The five explicitly contested files therefore resolve as follows:

- `bench/utils/app.py`: I4 only, ordered F-01 → F-07 → later F-14/F-12.
- `bench/utils/__init__.py`: I0 only, ordered process/redaction/env foundation → F-08 delegate → later F-10/F-12 compatibility.
- `bench/config/site_config.py`: I6 only; neither I0 nor I2 edits it while building generic path primitives.
- `easy-install.py`: I7 only; F-04 is admitted and F-18 is closed.
- `pyproject.toml`: I8 only; a lock dependency request and a Click policy change must be separate reviewed commits.

### 7.2 Dependency order

1. Complete `G-D` for F-01 through F-04 and freeze non-operational public test fixtures.
2. I0 lands `IF-PROC`, `IF-PATH`, `IF-REDACT`, the URL-parser portion of `IF-GIT`, typed safe errors, and contract tests from a clean code baseline.
3. If F-05 needs a new lock package, I8 lands only the approved dependency after `G-P`; otherwise this step is empty.
4. I2 lands F-01's `bench.py` sink and F-02, then the `IF-STATE` repository/lock and F-05 core.
5. From the approved I0 interfaces, I1 (F-04 CLI), I3 (F-03), and I7 (F-04 Easy Install) may work in parallel because their file scopes are exclusive. I4 branches from the accepted I2 tip so its F-01/F-05/F-06/F-07/F-08 changes and state-adapter tests compile against the frozen I2 token contract.
6. Integrate in this order: I0 → optional I8 lock dependency → I2 → all I4 P0/P1 changes → I3 → I1 → I7. Re-run all P0/P1 tests after each cross-owner adapter merge.
7. Close F-01 only after all three Git sink groups pass; close F-04 only after Bench CLI/internal/playbook and Easy Install sinks pass; close F-05 only after app mutations participate in the same lock/publication contract.
8. Start the P2/P3 branch only from the accepted P0/P1 integration tip. The only lower-priority code allowed earlier is the minimal shared interface/test slice named in section 3.

## 8. Recommended branches and worktree baselines

Audit reports contain private-disclosure material, so production PR branches should not inherit the audit-report commits.

| Purpose | Recommended branch/worktree | Baseline |
| --- | --- | --- |
| Evidence and matrix only | existing `audit/security-fix-matrix` worktree | `f81fe6f` plus this matrix commit |
| Shared production foundation | `fix/security-foundations` in a new isolated worktree | exact source `6dbfd026e3cb4ccd26725baba08e1a6f48e81588`, not `f81fe6f` |
| Foundation-based P0/P1 owner branches | `fix/security-i1-cli`, `fix/security-i2-state`, `fix/security-i3-rollback`, `fix/security-i7-easy-install` | approved `fix/security-foundations` commit; I2 additionally consumes an approved I8 lock-dependency commit if required |
| I4 app/Git owner branch | `fix/security-i4-app` | accepted I2 tip, including the optional approved I8 lock-dependency commit, so F-05 adapters use the frozen mutation token contract |
| Private P0/P1 integration | `fix/security-p0p1-integration` | foundation tip; merge/cherry-pick in section 7.2 order |
| Later findings | `fix/security-later-batch` plus owner-specific worktrees | accepted P0/P1 integration tip |
| Final upstream refresh | private integration branch after all BASE red/green tests pass | rebase/merge latest `origin/develop`, then repeat focused and full safe CI; do not silently replace the evidence baseline |

Each worktree must start clean, record `git rev-parse HEAD`, and avoid sharing generated caches or real Bench state. Tests that delete, move, kill a writer, or simulate concurrency must use verified test-owned temporary roots. No implementation branch should contain the six audit reports unless maintainers explicitly choose a private monolithic branch.

## 9. Closure criteria

A finding is not closed merely because its primary file changed.

- Every admitted defect must have a BASE-failing regression, repaired pass, and `git diff --check`. F-17 instead requires the recorded topology decision and a passing resolver/runtime matrix; F-18 has no admitted regression until its evidence gate opens.
- P0/P1 integration must prove no secrets or operational payloads appear in test names, fixtures, logs, exception text, or commit messages.
- Destructive tests must assert containment immediately before any real mutation; production-path sinks remain mocked where the report required that boundary.
- Shared-interface conformance must run in every consumer owner branch.
- F-05 must exercise kill-before-replace, concurrent writers, reload-under-lock, lock timeout, corrupt state, cross-file recovery/declared weaker guarantee, and token-based nested publication without lock reacquisition.
- F-07 must exercise chain, self-cycle, two-node cycle, shared dependency, authenticated/transport/status/parse failures, and genuine no-dependency input.
- F-17 can be closed only as a documented/tested topology decision, not as a claimed runtime bug repair.
- F-18's evidence/admission gate remains closed until R6's five-part gate is met and its status becomes `CONFIRMED`; an Easy Install change for F-04 does not alter that status. Confirmation then routes the implementation to the demonstrated first-bad owner and does not by itself admit a Bench patch.

## 10. Final implementation disposition

| Item | Final value |
| --- | --- |
| Audited production source (`BASE`) | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| Final code SHA | `f60f9d461ba82d60dc989ada91cee5bfae99d76f` |
| C1 | **GO for private maintainer review within the tested P0/P1 scope**; no open admitted/confirmed P0/P1 blocker; F-11 is adjudicated deferred P2, F-10 through F-16 retain the partial/deferred dispositions below, F-17/F-18 retain policy/evidence status, and review of the admitted integration additionally found the two P2 gaps recorded in the F-07/F-10 rows |
| C2 | **GO for private maintainer review within the tested P0/P1 scope**; 17-module CI list complete and no pseudo-tests |
| C3 | **GO for private maintainer review within the tested P0/P1 scope**; untested platforms/integrations remain explicit |

The final finding-by-finding status is:

| ID | Final code disposition | Final boundary or remaining work |
| --- | --- | --- |
| F-01 | **P0 repair implemented and verified** | Dynamic Git refs/remotes use literal argv and checked execution. Public release still requires private coordination. |
| F-02 | **P0 repair implemented and verified** | Bench drop is anchored, signature-checked, nonempty-checked, and revalidated at the sink. Private coordination remains required. |
| F-03 | **P0 repair implemented and verified** | Init rollback owns only created paths, preserves pre-existing/nonempty roots, serializes a target, and propagates nonzero failure. Private coordination remains required. |
| F-04 | **P0 repair implemented and verified across Bench and Easy Install** | CLI/process/playbook/Easy Install displays and exceptions use safe redacted data; Easy Install discards child output. Private coordination remains required. |
| F-05 | **P1 repair implemented and verified** | Persistent per-Bench lock, reload-under-lock, mutation token, pending generation, atomic replacement, and recovery landed. Native Windows locking remains **NOT TESTED / P2**. |
| F-06 | **P1 repair implemented and verified** | App delete/archive is anchored to the bound Bench and guarded against unsafe identity changes. |
| F-07 | **P1 repair implemented and verified** | Dependency transport/HTTP/auth/parse/cycle failures are typed and graph traversal is deterministic. A separate pre-existing P2 remains where clone/install failure can escape manifest publication. |
| F-08 | **P1 repair implemented and verified for the focused grammar** | App metadata consumes the structured Git URL parser; ambiguous forms fail closed. Untested URL/platform forms remain policy work. |
| F-09 | **Foundation behavior implemented and verified** | The structured runner preserves caller env precedence without mutating its mapping. Broader public-wrapper policy remains later compatibility work. |
| F-10 | **DEFERRED / open P2 caller gap** | Checked process primitives exist, but package-inventory errors can still become empty app sets in `bench/bench.py`. |
| F-11 | **DEFERRED / P2** | CLI secret handling landed; the separate parsed-command root-policy repair did not. Do not publish operational bypass detail. |
| F-12 | **PARTIAL: foundation and P0/P1 sinks only** | Full string-command/path-space migration and the distinct cron shell contract remain deferred. |
| F-13 | **PARTIAL: shared state foundation only** | Exclusion-file fail-closed behavior and its caller policy remain deferred. |
| F-14 | **DEFERRED / P2** | Literal ref verification and compatibility follow-ups do not implement the detached-tag/commit update policy or state-schema migration. |
| F-15 | **PARTIAL: generic path foundation only** | Full site-name enforcement remains deferred; forwarded Frappe impact remains only partially confirmed and untested. |
| F-16 | **DEFERRED / P2** | Exact distribution identity matching and folder-to-distribution policy did not land. |
| F-17 | **Conditional pinned-snapshot resolver incompatibility only** | No unconditional runtime defect was confirmed and no dependency range changed. Installation topology remains a policy/CI item. |
| F-18 | **INSUFFICIENT EVIDENCE; gate CLOSED** | No asset, workflow, Compose, image, volume, cache, or proxy upgrade fix landed. No causal attribution is admitted. |

The final 17-module suite passed 498 tests with 9 expected `setup.py` deprecation warnings. Full broad pytest was **NOT RUN**; full pre-commit was **NOT TESTED**; full-tree Ruff retained the same 13 pre-existing errors found at `BASE` and added 0. See [test evidence](test-evidence.md) and the [compatibility matrix](compatibility-matrix.md) for exact limits.

### 10.1 Finding-to-commit mapping

These short SHAs are primary repair commits and material compatibility follow-ups from `git log BASE..f60f9d4`. A shared foundation may appear in more than one row; its presence does not make a partial or deferred finding closed.

| ID | Primary repair commit(s) | Compatibility/hardening follow-up | Mapping boundary |
| --- | --- | --- | --- |
| F-01 | `f9a9d96`, `411a305`, `cc20b6c`, `1d97eb4` | `5355170`, `f520a80` | Process foundation plus all admitted Bench/App Git sinks; older-Git/ref compatibility retained. |
| F-02 | `3970e8d`, `43fb26d` | None | Shared path guard plus Bench drop consumer. |
| F-03 | `2d6ce84`, `e6f34a7`, `16b8d41`, `6b237cd`, `7b67b87` | None | Complete admitted init rollback series. |
| F-04 | `969dbb5`, `d685c31`, `2035ee5`, `e6afbc3`, `092c85b` | `1fe6f94`, `a58ce55`, `89d9d74`, `7cb6728`, `cdb0be3`, `cfcb988`, `7d342f0`, `ad02cbc`, `f60f9d4` | Shared redaction, Bench CLI, Easy Install, edge-case hardening, restored playbook return, and nonzero site failure. |
| F-05 | `fe3ab47`, `70d73b7`, `a8fe88e`, `9b23c65`, `c98712c`, `f51a42e`, `706c009` | `1ab2126` | File/lock foundation, paired state publication/recovery, App adapters, high-level owner, and Windows directory-fsync policy. |
| F-06 | `3970e8d`, `46fa77d` | `f1d5a9d`, `0dc0ab7` | Bound-Bench app removal plus path/token edge closure. |
| F-07 | `54c70f3`, `58e5618` | `f1d5a9d`, `b4dbe19`, `d917431` | Typed failures and graph resolution; ambiguous/name-tag dependency sources hardened. |
| F-08 | `862762c`, `c7b88c8` | `5a99b1e`, `f1d5a9d`, `b4dbe19`, `bec0a3f` | Structured parser plus App metadata consumer and ambiguity/repository-probe hardening. |
| F-09 | `f9a9d96` **(foundation-only)** | None | Env precedence/non-mutation behavior in the structured runner; broader wrapper policy remains open. |
| F-10 | **NONE — DEFERRED** | None | Checked primitives do not repair the inventory caller in `bench/bench.py`. |
| F-11 | **NONE — DEFERRED** | None | `d685c31` repairs redaction only, not parsed root-command policy. |
| F-12 | `f9a9d96` **(foundation/P0-P1 sinks only)** | None | Does not close the full caller migration or cron shell contract. |
| F-13 | `fe3ab47`, `70d73b7`, `a8fe88e`, `9b23c65`, `c98712c` **(shared foundation-only)** | None | Does not change exclusion-file fail-closed policy/callers. |
| F-14 | **NONE — DEFERRED** | `5355170`, `f520a80` **(compatibility only)** | Follow-ups preserve old Git/`HEAD` behavior; no detached-ref update policy or schema migration landed. |
| F-15 | `3970e8d` **(generic path foundation-only)** | None | No site-selector consumer enforcement; downstream effect remains partially confirmed. |
| F-16 | **NONE — DEFERRED** | None | No exact package/distribution identity repair. |
| F-17 | **NONE — POLICY/CI DEFERRED** | None | No dependency edit or topology matrix landed; only pinned-snapshot evidence exists. |
| F-18 | **NONE — INSUFFICIENT EVIDENCE / CLOSED** | None | No asset/workflow/Compose implementation was admitted. |

## 11. A12 private PR split and description contract

The current branch is a linear integration history, not an acceptable giant public security PR. A12 remains the required review split. Maintainers should coordinate privately, create staged branches, and reorder/cherry-pick the reviewed commits into dependency-safe PRs. PR numbers below are review buckets; they are not the current commit order and do not override code dependencies.

Every PR description must contain these exact headings: **Problem**, **Root Cause**, **Impact**, **Fix**, **Regression Test**, **Verification Commands**, **Compatibility Risk**, **Rollback**, and **Security Disclosure Status**. The concise content below is the minimum; maintainers may add non-sensitive detail privately.

### 11.1 A12 PR-to-commit and staging map

The current commits cross A12 review buckets, so this is a routing map, not a blind `cherry-pick` script. Maintainers must privately split cross-cutting commits where necessary and keep each stage based on the accepted predecessor shown below.

| A12 bucket | Current primary/follow-up commit source | Owner stage and required base | Final status |
| --- | --- | --- | --- |
| PR-1 dynamic Git refs | `f9a9d96`, `411a305`, `1d97eb4`, `cc20b6c`, `93b0af5`; follow-ups `5355170`, `f520a80` | I0 from `BASE`; I2 from accepted I0; I4 from accepted I2 | Implemented P0; private disclosure gate remains |
| PR-2 `bench drop` | `3970e8d`, `43fb26d` | I0 from `BASE`, then I2 from accepted I0 | Implemented P0; private disclosure gate remains |
| PR-3 init rollback | `2d6ce84`, `e6f34a7`, `16b8d41`, `6b237cd`, `7b67b87` | I3 from accepted C15 integration tip | Implemented P0; private disclosure gate remains |
| PR-4 Bench CLI redaction | I0 redaction `969dbb5`, `1fe6f94`, `a58ce55`, `89d9d74`, `7cb6728`, `cdb0be3`, `cfcb988`, `7d342f0`, `ad02cbc`; I1 `d685c31` | I0 from `BASE`; I1 from accepted I3 tip; no I7 commit in this bucket | Implemented P0; private disclosure gate remains |
| PR-5 atomic state/lock | `fe3ab47`, `70d73b7`, `a8fe88e`, `9b23c65`, `c98712c`, `f51a42e`, `706c009`; follow-up `1ab2126` | I0 → I2 → I4 → C15, each from its accepted predecessor | Implemented P1; native Windows lock remains **NOT TESTED / P2** |
| PR-6 dependency graph/Git URL | `54c70f3`, `862762c`, `5a99b1e`, `58e5618`, `c7b88c8`, `f1d5a9d`, `b4dbe19`, `d917431`, `bec0a3f` | I0 from `BASE`; I4 from accepted I2 tip | Implemented P1 focused scope |
| PR-7 cwd-independent App paths | `3970e8d`, `46fa77d`, `f1d5a9d`, `0dc0ab7`, `3653762`, `895616d`, `706c009` | I0 → accepted I2 prerequisite → I4 → C15 | Implemented P1 focused scope |
| PR-8 path spaces/env/root policy | `f9a9d96` foundation-only | I0 only; do not open as a completed consumer PR | **PARTIAL/DEFERRED P2** |
| PR-9 detached refs/site names/exact app matching | **NONE**; `5355170`/`f520a80` are PR-1 compatibility only | No production base admitted | **DEFERRED P2** |
| PR-10 Easy Install | `2035ee5`, `e6afbc3`, `092c85b`, `f60f9d4` | I7 from accepted I1 tip; sole owner of I7 | F-04 implemented; F-18 remains **INSUFFICIENT EVIDENCE / CLOSED** |

No staged PR may combine the ten buckets into one giant public diff. The exact landing sequence remains I0 → I2 → I4 → C15 → I3 → I1 → I7 even when one A12 review bucket contributes commits to more than one owner stage.

### PR-1 — remove shell execution of dynamic Git refs

##### Problem

Externally influenced Git identity reached string shell boundaries.

##### Root Cause

Git ref and remote operations were assembled as command strings instead of typed argv.

##### Impact

Shell reinterpretation occurred at a command-execution boundary.

##### Fix

Use the I0 structured runner and literal commit/ref verification in all admitted Bench and App Git sinks.

##### Regression Test

Run process, Bench Git-boundary, and App Git-boundary modules with non-operational fixtures.

##### Verification Commands

Run the relevant modules from the explicit command in [test evidence](test-evidence.md), changed-file Ruff, and `git diff --check`.

##### Compatibility Risk

Shell syntax is no longer accepted as ref syntax; older-Git and `HEAD` behavior needs the `5355170`/`f520a80` follow-ups.

##### Rollback

Revert consumers before I0 foundations using the [rollback guide](rollback-guide.md).

##### Security Disclosure Status

F-01 requires private maintainer coordination; no public payload detail.

### PR-2 — correct `bench drop` path basis and deletion guard

##### Problem

Drop could classify one directory and dispatch deletion against another path basis.

##### Root Cause

Site discovery mixed the target Bench with process cwd, and the sink lacked final identity/nonempty validation.

##### Impact

A nonempty Bench could be selected for recursive removal.

##### Fix

Anchor the root, validate the Bench signature and emptiness, and revalidate immediately before teardown.

##### Regression Test

Run `bench/tests/test_bench_paths.py` only inside verified temporary roots.

##### Verification Commands

Run the focused module, changed-file Ruff, and `git diff --check`.

##### Compatibility Risk

Unsafe symlink/cwd-dependent path spellings now fail closed.

##### Rollback

Revert PR-2 before removing the shared path foundation; never replace a revert with destructive history rewriting.

##### Security Disclosure Status

F-02 requires private maintainer coordination; do not publish a deletion recipe.

### PR-3 — repair `init --ignore-exist` rollback

##### Problem

Failure cleanup could remove pre-existing data and report success.

##### Root Cause

Rollback did not record ownership of created paths or preserve the original nonzero failure.

##### Impact

Existing roots could be lost and automation could continue after failure.

##### Fix

Track owned paths, serialize by canonical target, revalidate, preserve nonempty/pre-existing roots, and propagate failure.

##### Regression Test

Run `bench/tests/test_init_rollback.py` with test-owned temporary targets.

##### Verification Commands

Run the focused module, syntax compile, changed-file Ruff, and `git diff --check`.

##### Compatibility Risk

Callers that depended on swallowed failures now receive nonzero status; lock behavior is **NOT TESTED** natively on Windows.

##### Rollback

Revert I3 only after stopping init operations and taking target backups.

##### Security Disclosure Status

F-03 requires private maintainer coordination; no operational loss recipe.

### PR-4 — redact CLI log and failure secrets

##### Problem

Raw command data could reach logs, terminal output, and exceptions.

##### Root Cause

Display and exception paths lacked a shared fail-closed redaction contract.

##### Impact

Credentials or authenticated URL components could persist outside the child process.

##### Fix

Apply the I0 redactor only to the I0/I1 Bench CLI/internal/playbook surfaces. PR-10 is the sole owner of the standalone I7 Easy Install changes.

##### Regression Test

Run process-runner and CLI-security tests with placeholders only. Easy Install belongs solely to PR-10/I7.

##### Verification Commands

Run the relevant focused tests, inspect test/log output for placeholder leakage, and run `git diff --check`.

##### Compatibility Risk

Raw exception and log strings are intentionally no longer stable; plugin-specific argument forms remain **NOT TESTED**.

##### Rollback

Reverting reopens the disclosure surface and does not sanitize existing logs; revert I1 before I0. PR-10 owns the separate I7 reversal.

##### Security Disclosure Status

F-04 requires private maintainer coordination. No report has been sent and no public PR is authorized.

### PR-5 — atomic app state and Bench lock

##### Problem

Concurrent or interrupted publication could leave empty, corrupt, lost, or cross-generation manifests.

##### Root Cause

`apps.txt` and `apps.json` were truncated directly without one persistent lock and recovery authority.

##### Impact

The app tree and published manifests could disagree.

##### Fix

Add durable file primitives, a per-Bench lock, one outer mutation token, pending generation checksums, ordered replacement, and recovery.

##### Regression Test

Run files, state consistency, Bench mutation-owner, and App state-adapter modules.

##### Verification Commands

Run the explicit security suite, the legacy app-state node, Python compile checks, and `git diff --check`.

##### Compatibility Risk

Low-level mutators now require a token; Windows directory `fsync` is weaker and native `msvcrt` locking is **NOT TESTED**.

##### Rollback

Recover every pending generation with current code before reverting I4, then I2, then I0 state layers.

##### Security Disclosure Status

Coordinate privately; do not publish destructive scheduling detail before deployment.

### PR-6 — dependency graph, cycles, and Git URL parser

##### Problem

Dependency failures became “none,” cycles/shared nodes broke ordering, and valid URLs were parsed by delimiters.

##### Root Cause

Traversal had no shared graph state or typed failures, while URL metadata was parsed repeatedly and inconsistently.

##### Impact

Dependencies could be skipped, repeated, misordered, or associated with the wrong repository identity.

##### Fix

Use typed dependency errors, deterministic topological traversal, and one structured Git URL parser.

##### Regression Test

Run dependency-resolution, Git URL, App Git URL, and exception modules.

##### Verification Commands

Run the focused modules, changed-file Ruff, syntax compile, and `git diff --check`.

##### Compatibility Risk

Previously tolerated ambiguous URLs now fail closed; real network/provider behavior remains **NOT TESTED**.

##### Rollback

Revert I4 consumers before the parser/error foundation.

##### Security Disclosure Status

Standard coordinated repair; fixtures must contain no authenticated URL or operational payload.

### PR-7 — make App paths independent of cwd

##### Problem

App delete/archive/cache/process operations could act on cwd instead of the bound Bench.

##### Root Cause

Low-level App paths were assembled relative to ambient process state.

##### Impact

A same-named app in a different Bench could be mutated.

##### Fix

Bind paths and subprocess cwd to one canonical Bench, validate app names/cache roots, and revalidate at mutation sinks.

##### Regression Test

Run App path, App Git-boundary, and App state-adapter modules.

##### Verification Commands

Run those modules, changed-file Ruff, and `git diff --check`.

##### Compatibility Risk

Cwd-dependent and unsafe symlink/cache integrations now fail closed.

##### Rollback

Revert C15 before I4, and I4 before I2/I0 path/state foundations.

##### Security Disclosure Status

Coordinate the cross-Bench repair without publishing mutation recipes.

### PR-8 — path spaces, environment, and root judgment

##### Problem

String commands split spaced paths, env precedence was reversed, and raw argument positions misclassified root policy.

##### Root Cause

Command strings, mutable env merging, and unparsed `sys.argv` were used as policy inputs.

##### Impact

Commands could fail or receive wrong environment data, and privilege policy could be applied incorrectly.

##### Fix

Only the structured runner/env foundation landed in this P0/P1 series. Full argv/cron migration and parsed root-command policy remain **DEFERRED / P2**.

##### Regression Test

Current evidence is process-runner coverage only; future work requires command-argv and CLI-permission suites.

##### Verification Commands

Do not mark PR-8 complete until the future full caller list and supported platform matrix pass.

##### Compatibility Risk

Public string API, cron quoting, Windows behavior, aliases, and plugins remain unresolved or **NOT TESTED**.

##### Rollback

Any future consumer must be reverted before I0; the present env foundation follows the main rollback guide.

##### Security Disclosure Status

F-11 operational detail remains private; this deferred PR is not authorized for public opening.

### PR-9 — detached refs, site names, and exact app matching

##### Problem

Detached refs lose kind/fail update, site selectors lack one direct-name contract, and raw package text can misidentify apps.

##### Root Cause

Symbolic-branch assumptions, unvalidated path components, and substring inventory matching are used.

##### Impact

Updates can stop after side effects, site operations can address unintended paths, and the wrong dev-dependency set can be selected.

##### Fix

This A12 bucket remains **DEFERRED / P2**. Generic Git/path/state primitives do not close its consumer policies.

##### Regression Test

Future work requires typed-ref/state, site-path/CLI, and exact package-inventory suites.

##### Verification Commands

Do not mark PR-9 complete without native update scenarios, downstream selector validation, and exact identity matrices.

##### Compatibility Risk

Immutable-pin policy, state migration, symlink policy, downstream Frappe behavior, and app-folder aliases remain unresolved.

##### Rollback

No PR-9 production change exists in this integration to revert.

##### Security Disclosure Status

Deferred coordinated work; forwarded downstream impact must remain described as partially confirmed.

### PR-10 — Easy Install F-04 repair; F-18 remains root-cause-gated

##### Problem

Confirmed F-04 Easy Install failures exposed raw child details, and site-creation failure could be treated as continued setup. Separately, F-18 reports missing upgrade assets without a localized first-bad layer.

##### Root Cause

F-04 lacked a standalone safe failure contract. F-18 has **no confirmed root cause**.

##### Impact

Confirmed failure paths could expose sensitive data or continue after site failure; F-18 impact cannot yet be assigned to a Bench-owned layer.

##### Fix

Stage only the confirmed I7 redaction/output-discard/fail-fast work after I0/I1. Admit no F-18 asset, workflow, Compose, volume, cache, or proxy patch.

##### Regression Test

Run `bench/tests/test_easy_install.py` plus process-redaction conformance. A future F-18 patch requires two pinned retained-volume A→B reproductions and artifact/HTTP parity.

##### Verification Commands

Run the 101-test Easy Install/process subset, the full explicit suite, offline build, and `git diff --check`.

##### Compatibility Risk

Automation now receives nonzero site failure and no raw child output. Docker/TTY/network/service behavior remains **NOT TESTED**.

##### Rollback

Use `f60f9d4` → `092c85b` → `e6afbc3` → `2035ee5`; never deploy an intermediate state.

##### Security Disclosure Status

F-04 requires private coordination. F-18 remains **INSUFFICIENT EVIDENCE**, with no causal or public patch claim authorized.

### 11.2 Landing order versus A12 numbering

The dependency-safe implementation order is `I0 → I2 → I4 → C15 → I3 → I1 → I7`. I4 branches from the accepted I2 tip. A12 PR numbering groups review topics but does not authorize landing a consumer before its foundation. Maintainers must privately stage/reorder or cherry-pick the current commits to meet that dependency order, rerunning cross-owner tests after each integration. PR-8 and PR-9 remain deferred; F-18 content in PR-10 remains closed. Use several private staged PRs, not one giant public PR.

## 12. Final release and disclosure gate

Technical C1/C2/C3 review is GO for private maintainer review within the exact tested P0/P1 scope in [test evidence](test-evidence.md), but public release is not automatically authorized:

- F-01 through F-04 require private maintainer coordination;
- no report has been sent, and no public push or pull request has been made;
- the evidence set contains no real secret or copyable exploit payload;
- authorization/coordination remains required before PR creation, push, publication, or release;
- all **PARTIAL**, **DEFERRED**, **NOT TESTED**, **PARTIALLY CONFIRMED**, and **INSUFFICIENT EVIDENCE** labels remain open and must not be rewritten as compatible or fixed.
