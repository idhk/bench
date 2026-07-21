# R5 app dependency, Git URL, pinned-ref, and Click audit

## A1-1 Scope and executive verdict

- Audit task: `[BCH-02]`, findings F-07, F-08, F-14, F-16, and F-17.
- Repository/worktree: `/Users/mac/dev/frappe-bench/.orchestration/worktrees/r5-app-dependencies`.
- Branch: `audit/r5-app-dependencies`.
- Audited base and initial `HEAD`: `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` (`feat(completions): add filesystem path tab completion (#1723)`).
- Audit date: 2026-07-21.
- Initial state: clean (`git status --short --branch` printed only `## audit/r5-app-dependencies`).
- Change boundary: no production or test file was edited. This report is the only intentional repository change.

| Finding | Status | Confidence | Short result |
|---|---|---:|---|
| F-07 | **CONFIRMED** | High | Remote discovery failures become an empty dependency list; traversal has no graph-wide visiting/resolved state, so a two-node cycle recurses until `RecursionError`, and a shared dependency is traversed twice and can be emitted after a dependent. |
| F-08 | **CONFIRMED** | High | Manual colon/slash/dot splitting does not implement Git URL grammar. `ssh://`, ports, bracketed IPv6, non-`git` SCP users, and dotted repository names are parsed incorrectly. |
| F-14 | **CONFIRMED** | High | Ref-sensitive paths assume a symbolic branch. Core-app detachment fails in preflight after `patches.run` and before maintenance mode/backup/pull; custom-app detachment fails when `pull_apps` reaches that app, before that app's pull/reset but potentially after maintenance mode, optional backup, earlier app updates, or a pre-branch unshallow fetch. Mounted metadata also discards the tag/commit identity. |
| F-16 | **CONFIRMED** | High | Installed-app selection performs a raw substring search across the complete `pip freeze` text, causing both false positives and PEP 503 normalization false negatives. |
| F-17 | **NOT CONFIRMED as an unconditional runtime defect; CONFIRMED as a conditional resolver incompatibility** | High for the tested topology and pinned dependency snapshots | Bench ran successfully with Click 8.2.1. The audited Bench snapshot's `~=8.2.0` constraint is compatible with the 2026-07-21 pinned Frappe v15 snapshot identified in A1-8, but has no version intersection with the pinned v16/develop snapshots identified there when those exact snapshots are co-installed. |

## A1-2 Method, safety, and root-cause hypotheses

The audit combined exact source tracing, Git history/blame, no-network mocks, pure-Python compatibility checks, and temporary local Git repositories. All remote examples used `example.invalid`; the authenticated-endpoint case used fake responses and no credential material. Temporary repositories were created through `tempfile.TemporaryDirectory` and removed on exit. Commands that would pull, fetch, or reset were captured through a fake `Bench.run` rather than executed.

No matching prior gstack learning was returned for either the broad investigation query or `dependency-resolver`.

Root-cause hypotheses, all confirmed by the matrices below:

1. F-07: dependency fetch/parse failures are intentionally downgraded by a blanket `except Exception`, while the recursive function allocates a new `OrderedDict` for every frame instead of sharing `visiting` and `resolved` state.
2. F-08: one parser handles several incompatible URL grammars by delimiter splitting, and `_repo.split(".")[0]` removes everything after the first dot rather than only a terminal `.git` suffix.
3. F-14: repository state is modeled as a branch string, not a typed Git ref (`branch`, `tag`, or immutable commit). Ref-sensitive paths assume a symbolic branch: core apps in preflight after `patches.run` and before maintenance mode/backup/pull, and custom apps when `pull_apps` reaches each app after earlier update side effects may already have occurred.
4. F-16: a package identifier is compared against a display serialization (`pip freeze` output) instead of parsed, canonical distribution names.
5. F-17: Bench and Frappe can occupy separate Python environments, but the Click constraints in the 2026-07-21 pinned Frappe v16/develop snapshots identified in A1-8 become a hard resolver conflict when those exact snapshots are co-installed with the audited Bench snapshot.

No freeze-state file was written: the investigation spans `bench/app.py`, `bench/utils/app.py`, `bench/bench.py`, `bench/utils/bench.py`, `bench/utils/__init__.py`, and `pyproject.toml`, while the assignment already imposes the narrower edit lock of this report only.

## A1-3 Call graphs with exact source lines

### Dependency resolution and installation

```text
bench.cli.cli
  bench/cli.py:65-137
    -> bench.commands.bench_command registration
       bench/commands/__init__.py:13-37,40-63
    -> bench.commands.make.get_app --resolve-deps
       bench/commands/make.py:130-191
    -> bench.app.get_app
       bench/app.py:659-753
       -> App(...) URL metadata
          bench/app.py:50-164
       -> make_resolution_plan
          bench/app.py:608-625
          -> App._get_dependencies
             bench/app.py:277-290
             -> get_required_deps
                bench/utils/app.py:183-199
             -> required_apps_from_hooks
                bench/utils/app.py:202-212
       -> install_resolved_deps(reversed(resolution.items()))
          bench/app.py:792-860
```

### Update of checked-out apps

```text
bench.commands.update.update
  bench/commands/update.py:9-71
    -> bench.utils.bench.update
       bench/utils/bench.py:442-515
       -> validate_branch
          bench/utils/bench.py:667-694
          -> get_current_branch
             bench/utils/app.py:176-180
       -> is_version_upgrade -> get_upstream_version -> get_current_branch
          bench/utils/app.py:24-38,141-180
       -> pull_apps
          bench/app.py:977-1050
          -> get_current_branch
             bench/utils/app.py:176-180
          -> git pull or fetch/reset only after a symbolic branch is returned
             bench/app.py:1036-1049
```

The symbolic-branch assumption is reached at two different side-effect boundaries: core apps are checked by `validate_branch` in preflight after `patches.run` and before maintenance mode/backup/pull, while each custom app is checked only when `pull_apps` reaches it, after maintenance mode, optional backup, and earlier app updates may already have run; a shallow custom app can also be unshallowed before its branch check.

### Installed-app matching

```text
install_python_dev_dependencies
  bench/utils/bench.py:80-114
    -> Bench.get_installed_apps
       bench/bench.py:160-174
       -> uv/pip freeze string
       -> `app in installed_packages` raw substring test
```

### Click runtime

```text
frappe-bench project requirement
  pyproject.toml:21-31 (Click is line 22)
    -> bench CLI imports click
       bench/cli.py:9-15
    -> MultiCommandGroup imports private click.core._check_nested_chain
       bench/utils/cli.py:1-35
```

## A1-4 F-07: swallowed discovery failures and graph-local traversal state

**Status: CONFIRMED.**

### Exact evidence

- `App._get_dependencies` catches every exception in the remote path and returns `[]`: `bench/app.py:286-290`.
- The local path only catches `IndexError`, so equivalent malformed hooks can fail differently: `bench/app.py:280-285`.
- `get_required_deps` makes an unauthenticated GitHub API request, does not call `raise_for_status`, supplies no timeout, treats any JSON containing `message` as a reason to try the public raw URL, and returns its text without validating status: `bench/utils/app.py:183-199`. Its `lru_cache(maxsize=5)` can suppress a second identical remote request, but it is not graph state and does not prevent repeated local reads, `_get_dependencies` calls, or hook parsing: `bench/utils/app.py:183-212`, `bench/app.py:277-290`.
- `required_apps_from_hooks` assumes its regex matched and subscripts `_req_apps_tag` directly: `bench/utils/app.py:202-212`.
- Each recursive call creates a fresh `resolution = OrderedDict()` and checks only that frame's mapping: `bench/app.py:608-623`. There is no shared `visiting` set for cycle detection and no shared `resolved` set for deduplication.
- Installation reverses the resulting insertion order: `bench/app.py:805-859`.

### Safe graph matrix

The harness replaced `App` construction and branch validation with deterministic fakes. It did not access a network or filesystem.

| Graph | Observed insertion order | Observed reversed install order | `_get_dependencies` calls | Result |
|---|---|---|---|---|
| `A -> B -> C` | `A, B, C` | `C, B, A` | A=1, B=1, C=1 | Terminates; correct for this chain. |
| `A -> A` | `A` | `A` | A=1 | Terminates only because A is in the current frame; silently ignores the invalid self-edge and leaves `A.local_resolution=[]`. |
| `A -> B -> A` | none | none | A=39, B=38 with test recursion limit 80 | `RecursionError`; no deterministic cycle diagnostic. |
| `A -> {B,C}`, `B -> D`, `C -> D` | `A, B, D, C` | `C, D, B, A` | A=1, B=1, C=1, **D=2** | Shared node D is traversed twice. An identical remote lookup may hit `get_required_deps`' small cache, while local reads and hook parsing repeat. C is emitted before its dependency D, so reversal is not a valid topological ordering. |

The shared-dependency result is important: this is not only a performance defect. The local-dictionary merge plus global reversal can violate dependency-before-dependent ordering.

### Safe authenticated/transport failure matrix

| Mock case | Calls observed | Returned value | User-visible exception |
|---|---|---|---|
| API JSON `{"message": "authentication required"}`, then raw text `404: Not Found` | API URL then raw URL; API had only `params={"ref":"develop"}`, raw call had no auth kwargs | `[]` | None |
| `requests.ConnectionError("mock transport failure")` | First API call | `[]` | None |

This proves that inability to inspect dependencies is represented identically to “the app declares no dependencies.” A private or temporarily unavailable app can therefore be installed without its required apps.

### Minimal remediation contract and tests

Use one traversal context for the complete graph, with separate `visiting` and `resolved` states. Emit dependencies in postorder or perform an explicit topological sort. Treat a repeated `visiting` node as a cycle and report the full safe app-name chain. Treat a `resolved` node as a deduplicated reuse. Do not catch `Exception`; distinguish “hooks exist and declare no dependencies” from HTTP/auth/transport/parse failures.

Minimum regression cases:

1. `A -> B -> C` installs `C, B, A`.
2. `A -> A` returns a deterministic cycle/invalid-self-dependency error according to an explicit policy.
3. `A -> B -> A` returns a deterministic cycle error containing `A -> B -> A`, not `RecursionError`.
4. Shared D is resolved/traversed once and precedes both B and C; test remote and local dependency sources separately so HTTP-cache behavior cannot conceal repeated graph work.
5. A mocked 401/403/404, timeout, invalid JSON, invalid base64, and malformed hooks body cannot become `[]` silently.
6. A genuine hooks file with no `required_apps` follows an explicit, tested “no dependencies” path.

## A1-5 F-08: structured Git URL compatibility

**Status: CONFIRMED.**

### Exact evidence

- URL classification is one regular expression: `bench/utils/__init__.py:496-499`.
- `AppMeta` derives a mount path with `urlparse`, but then delegates remote metadata to the manual parser: `bench/app.py:82-85,103-106`.
- The parser special-cases only strings beginning `git@` or `ssh://`, splits SSH at the last colon, and splits HTTP at slashes: `bench/app.py:136-145`.
- Repository normalization is `_repo.split(".")[0]`: `bench/app.py:147-149`.
- Original URL inputs are returned unchanged for cloning, but `repo` controls expected directory/state/install names: `bench/app.py:151-164,187-206,696-698,764-787`.
- Existing tests cover one standard HTTPS URL and the nonstandard `git@github.com:22:frappe/frappe` spelling only: `bench/tests/test_utils.py:13-29,102-105`.

### Compatibility matrix

Expected metadata for all successful cases is host/port preserved structurally, namespace `org`, and terminal repository name with only a final `.git` removed.

| Input family | Safe input used | Observed | Verdict |
|---|---|---|---|
| HTTPS | `https://git.example.com/org/repo.git` | host `git.example.com`, org `org`, repo `repo` | PASS |
| SCP-style, `git` user | `git@git.example.com:org/repo.git` | host/org/repo correct | PASS |
| SCP-style, other user | `deploy@git.example.com:org/repo.git` | `is_git_url=True`, then `ValueError: not enough values to unpack` | FAIL |
| `ssh://` with port | `ssh://git@git.example.com:2222/org/repo.git` | host `git.example.com`, **org `2222/org`** | FAIL |
| `ssh://` without port | `ssh://git@git.example.com/org/repo.git` | **host `ssh`, org `//git@git.example.com/org`** | FAIL |
| `ssh://`, bracketed IPv6 + port | `ssh://git@[2001:db8::1]:2222/org/repo.git` | IPv6 host retained, **org `2222/org`** | FAIL |
| `ssh://`, bracketed IPv6, no port | `ssh://git@[2001:db8::1]/org/repo.git` | **host `[2001:db8:`, org `1]/org`** | FAIL |
| HTTPS, bracketed IPv6 + port | `https://[2001:db8::1]:8443/org/repo.git` | HTTP metadata correct; generated SCP form is ambiguous, but original clone URL is retained | PASS for original HTTPS clone; generated conversion NOT VALIDATED |
| HTTPS dotted repository | `https://git.example.com/org/repo.name.git` | **repo/app name `repo`** | FAIL |
| SCP dotted repository | `git@git.example.com:org/repo.name.git` | **repo/app name `repo`** | FAIL |

For dotted repositories, Git would derive a checkout directory such as `repo.name`, while Bench records and later looks for `repo`. That can break `check_existing_dir`, installation, and state sync even though the original clone URL itself is valid.

### Minimal remediation contract and tests

Define one parser result containing `scheme/form`, `user`, `host`, optional `port`, namespace/path segments, and repository. Use `urllib.parse.urlsplit` for URI forms and a dedicated anchored SCP-form parser for `[user@]host:path`. Validate bracketed IPv6 before separating port. Remove only a case-sensitive or explicitly policy-normalized terminal `.git` suffix, never split on the first dot. Preserve the original URL for clone/auth behavior.

Add a parameterized test for every matrix row and assert both parsed metadata and any generated canonical URL. Also cover nested namespaces and trailing slash/query/fragment policy; those were not exercised here.

## A1-6 F-14: detached HEAD, tags, and commit pins during update

**Status: CONFIRMED.**

### Exact evidence

- Mounted-disk initialization asks GitPython for `active_branch.name`; a detached repository raises `TypeError`, after which both `tag` and `branch` are set to `None`: `bench/app.py:117-129`.
- `get_current_branch` executes only `git symbolic-ref -q --short HEAD`: `bench/utils/app.py:176-180`.
- Core `bench update` calls `validate_branch` in preflight after `patches.run` and before maintenance mode/backup/pull; Frappe or ERPNext detached at a tag/commit fails there: `bench/utils/bench.py:452-496,667-694`.
- Version-upgrade detection also derives the upstream ref from `get_current_branch`: `bench/utils/app.py:24-38,141-180`.
- Custom apps reach the same failure in `pull_apps` before that app's pull/reset: `bench/app.py:1013-1049`. In the complete update flow this is after maintenance mode and optional backup, and earlier apps may already have updated: `bench/utils/bench.py:487-496`. A shallow custom app can also execute `git fetch <remote> --unshallow` before branch discovery when `reset=False`: `bench/app.py:1029-1036`.
- `--reset` does not help because branch discovery occurs before the reset commands: `bench/app.py:1036-1047`.
- State initialization without an explicit branch uses `git rev-parse --abbrev-ref HEAD`, which records the literal string `HEAD` for detached repositories: `bench/bench.py:230-255`. The commit hash is retained, but the state does not say whether the requested ref was a tag or commit.

### Temporary local Git matrix

Environment: Apple Git 2.50.1 on Darwin 25.5.0 arm64. The branch case used `main`; the tag case detached at `v1.0.0`; the commit-pin case detached at an untagged commit. Network/destructive commands were captured, not executed.

| Checkout mode | `symbolic-ref` | `rev-parse --abbrev-ref HEAD` | exact-tag probe | `get_current_branch` | mounted `App` metadata | `pull_apps(reset=False/True)` |
|---|---|---|---|---|---|---|
| Branch | rc 0, `main` | `main` | rc 128 | `main` | branch/tag `main` | Both paths reached captured branch commands successfully. |
| Tag-detached | rc 1, empty | `HEAD` | rc 0, `v1.0.0` | `CalledProcessError` rc 1 | branch/tag both `None` | Both paths raised rc 1 before any captured `Bench.run`. |
| Commit-detached | rc 1, empty | `HEAD` | rc 128 | `CalledProcessError` rc 1 | branch/tag both `None` | Both paths raised rc 1 before any captured `Bench.run`. |

Captured branch commands were:

- normal pull: `git pull  origin main`, then bytecode cleanup;
- reset: `git fetch --all`, `git reset --hard origin/main`, then bytecode cleanup.

In this non-shallow, single-app harness, no corresponding command was issued for either detached mode. That observation is deliberately narrower than the complete update flow: core-app validation fails in preflight after `patches.run` but before maintenance mode/backup/pull, while a detached custom app can be reached after maintenance mode, optional backup, earlier app updates, or the pre-branch unshallow path described above.

### Required policy decision and minimal tests

The code needs a typed ref model (`ref_kind`, `ref_name`, resolved commit) before implementation. The safest default for immutable tags/commits is to report them as pinned and skip moving them unless the user explicitly chooses a new ref. A tag and commit must never be converted to remote branch `HEAD` implicitly.

Minimum temporary-repository tests:

1. Branch checkout continues to pull/reset the named remote branch.
2. Exact tag checkout is recognized as a tag and follows the selected immutable-pin policy.
3. Untagged detached commit is recognized as a commit and follows the selected immutable-pin policy.
4. `--reset` never constructs `remote/HEAD` for a detached repository.
5. State round-trip retains ref kind, requested tag/commit, and resolved commit hash.
6. Both core-app preflight and custom-app pull paths report the same actionable diagnostic.

## A1-7 F-16: exact normalized installed-app matching

**Status: CONFIRMED.**

### Exact evidence

`Bench.get_installed_apps` obtains one complete freeze string and evaluates `app in installed_packages`: `bench/bench.py:160-174`. This method is used when no explicit app list is passed to `install_python_dev_dependencies`: `bench/utils/bench.py:80-94`.

### Safe mock matrix

The comparison result below is the current method versus parsing the distribution name and applying PEP 503 canonicalization (lowercase and collapse `-`, `_`, and `.` runs to `-`).

| Bench app | Freeze line | Current result | Normalized exact result | Defect |
|---|---|---|---|---|
| `erpnext` | `erpnext==15.0` | included | included | none |
| `erp` | `erpnext==15.0` | **included** | excluded | prefix false positive |
| `foo` | `foobar==1.0` | **included** | excluded | other-package false positive |
| `my_app` | `my-app==1.0` | **excluded** | included | underscore/hyphen false negative |
| `My.App` | `my-app==1.0` | **excluded** | included | case/dot normalization false negative |
| `private` | `other @ file:///tmp/private-build` | **included** | excluded | substring in direct-reference path false positive |
| `my_app` | `-e git+https://example.invalid/org/repo.git#egg=my-app` | **excluded** | included | legacy editable canonical-name false negative |

### Minimal remediation contract and tests

Parse each freeze record into a distribution name, including direct references and legacy editable `#egg=` forms, canonicalize both sides with the packaging name rule, and compare equality in sets. Do not search URLs, versions, hashes, or paths. Tests should include every row above, multiple lines, comments/blanks, excluded apps, and freeze-command failure.

One remaining design issue must be explicit: a Bench app folder can differ from the Python distribution name (`get_app_name` handles this elsewhere at `bench/utils/app.py:243-284`). Canonical equality fixes punctuation/case, but not arbitrary folder-to-distribution aliases. A complete fix should compare the distribution name declared by the app rather than assume the folder name is always that distribution name.

## A1-8 F-17: Click constraint classification

**Status: NOT CONFIRMED as an unconditional runtime defect; CONFIRMED as a conditional hard resolver incompatibility.**

### Local runtime evidence

- Bench declares `Click~=8.2.0`: `pyproject.toml:22`, meaning Click `>=8.2.0,<8.3.0`.
- Assigned audit environment: Python 3.14.5, Click 8.2.1, frappe-bench 5.0.0.dev0.
- The `frappe` distribution was **not installed** in the assigned audit venv, so the local runtime result exercises Bench alone, not a co-installed Bench/Frappe environment.
- `uv pip check` checked 36 packages and reported `All installed packages are compatible`.
- `bench --help` and `bench --version` both exited 0; version output was `5.0.0-dev`.
- `bench/tests/test_completions.py` passed: 17 tests and 27 subtests.
- Bench resolves its app interpreter from `<bench>/env/bin/python`: `bench/bench.py:74-76` and `bench/utils/bench.py:34-50`. App installation targets that interpreter explicitly: `bench/app.py:935-950`. This supports, but does not by itself mandate, an isolated CLI/app-environment topology.

No Bench runtime error was reproduced under the declared Click range. The private Click helper `_check_nested_chain` at `bench/utils/cli.py:3,28` works in the tested Click 8.2.1 environment; this audit has no runtime evidence for other Click versions and makes no compatibility claim for them.

### Ecosystem constraint matrix

The moving Frappe branch tips were sampled once on 2026-07-21, resolved to the following immutable commits, and inspected only at those commits:

- snapshot labeled v15 at `a3d8090ba80cb91d3ed72ea90bec67df201db5c1`: <https://github.com/frappe/frappe/blob/a3d8090ba80cb91d3ed72ea90bec67df201db5c1/pyproject.toml> declares `Click~=8.2.0`.
- snapshot labeled v16 at `f33ac3f00ab818e21b25ddbec93efb653fd9aa1b`: <https://github.com/frappe/frappe/blob/f33ac3f00ab818e21b25ddbec93efb653fd9aa1b/pyproject.toml> declares `Click~=8.3.1`.
- snapshot labeled develop at `bab93dcf1338aaa7023f0ad365e6834e393ffdde`: <https://github.com/frappe/frappe/blob/bab93dcf1338aaa7023f0ad365e6834e393ffdde/pyproject.toml> declares `Click~=8.4.1`.

| Same-environment pair | Sampled common releases | Result |
|---|---|---|
| Audited Bench snapshot `6dbfd02` (`~=8.2.0`) + pinned Frappe v15 snapshot `a3d8090` (`~=8.2.0`) | 8.2.0, 8.2.1, 8.2.2 | Satisfiable |
| Audited Bench snapshot `6dbfd02` (`~=8.2.0`) + pinned Frappe v16 snapshot `f33ac3f` (`~=8.3.1`) | none | Unsatisfiable |
| Audited Bench snapshot `6dbfd02` (`~=8.2.0`) + pinned Frappe develop snapshot `bab93dc` (`~=8.4.1`) | none | Unsatisfiable |

The corresponding intervals are audited Bench `[8.2.0,8.3.0)`, pinned Frappe v16 snapshot `f33ac3f` `[8.3.1,8.4.0)`, and pinned Frappe develop snapshot `bab93dc` `[8.4.1,8.5.0)`. This is not merely a resolver warning if those exact project snapshots are requirements of the same Python environment: the specifier ranges are disjoint and a conforming resolver must fail. It is also not evidence of a Bench runtime crash in the isolated topology, where the external Bench CLI/tool environment can keep Click 8.2.x while the Bench site's Python environment installs one of the inspected Frappe snapshots and its Click version.

Throughout this F-17 section, “v15,” “v16,” and “develop” mean only the three immutable snapshot SHAs recorded above. The evidence does not describe the branches before or after the 2026-07-21 sampling instant; any later compatibility statement requires newly resolved and recorded SHAs.

### Minimum follow-up tests

1. Preserve a CLI smoke test (`--help`, `--version`, command registration, completions) across every Click version admitted by Bench.
2. Add a CI resolver matrix for the three recorded Frappe snapshot SHAs under the actual installation topology; do not label results as moving-branch compatibility.
3. If co-installation is supported, align Click ranges and run the CLI suite under the common range; if isolation is the contract, document and test that the Bench CLI distribution is not injected into the Frappe app environment.
4. Before any separately proposed widening to Click 8.3/8.4, gather new Bench runtime evidence for the private `_check_nested_chain` import and `MultiCommandGroup.add_command`; those versions were **NOT TESTED** here, and the pinned Frappe constraint matrix does not establish their Bench runtime compatibility.

## A1-9 Existing coverage gaps and minimal test ownership

| Finding | Existing coverage | Minimum new test location/shape |
|---|---|---|
| F-07 | No resolver graph, cycle, shared-node, auth, or parse-failure tests found. | New focused resolver tests under `bench/tests/`, preferably `test_app.py`, with fake App/fetch objects and no network. |
| F-08 | `bench/tests/test_utils.py:13-29` covers one HTTPS case; lines 102-105 cover one unusual SSH-port spelling. | Parameterized URL grammar table in `bench/tests/test_utils.py` or a focused parser test module. |
| F-14 | `bench/tests/test_utils.py:47-100` creates only a branch-attached Git repository. | Temporary Git branch/tag/commit-pin cases for metadata, state, preflight, pull, and reset. |
| F-16 | No direct `get_installed_apps` matching test found. | Pure freeze-output parser/name canonicalization table; no real environment mutation. |
| F-17 | Completion tests exercise the installed Click version only. | Click-version CLI matrix plus resolver smoke tests against the three pinned Frappe SHAs in A1-8; compatibility with any later branch state requires newly pinned evidence. |

## A1-10 Production and remediation file ownership

This audit owns only `reports/R5-app-dependencies.md`. Suggested remediation ownership by code surface:

| Surface | Findings | Responsibility |
|---|---|---|
| `bench/app.py` | F-07, F-08, F-14 | Graph traversal/order; App URL/ref metadata; resolved-install behavior; pull behavior. |
| `bench/utils/app.py` | F-07, F-14 | Dependency transport/parser error contract; Git ref inspection. |
| `bench/utils/__init__.py` | F-08 | Git URL recognition if retained separately from structured parsing. |
| `bench/bench.py` | F-14, F-16 | Persistent typed ref state; installed distribution-name matching. |
| `bench/utils/bench.py` | F-14, F-16 | Update preflight and caller behavior; development dependency selection. |
| `pyproject.toml` and CI metadata | F-17 | Supported Click range and cross-Frappe compatibility policy. |
| `bench/tests/` | all | No-network unit matrices and temporary local Git coverage described above. |

Avoid splitting F-07 across unrelated one-off guards: cycle detection, deduplication, topological order, and error semantics share one graph-resolution contract. Avoid fixing F-08 only in `is_git_url`; recognition and metadata parsing must agree on one grammar.

## A1-11 Command and exit ledger

All commands below ran from the assigned worktree unless a temporary directory is stated.

| Command | Exit | Evidence/result |
|---|---:|---|
| `git branch --show-current` | 0 | `audit/r5-app-dependencies` |
| `git rev-parse HEAD` | 0 | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| `git status --short --branch` (initial) | 0 | branch header only; clean |
| `find .. -name AGENTS.md -o -name CLAUDE.md` | 0 | no additional repository-local guidance found |
| `rg`, `nl -ba`, `git log`, `git show`, `git blame` over the files/lines cited above | 0 | call graph, history, and exact-line evidence |
| `/Users/mac/.claude/skills/gstack/bin/gstack-learnings-search --limit 10 --query "debug investigation root cause hypothesis bug fix"` | 0 | no result |
| `/Users/mac/.claude/skills/gstack/bin/gstack-learnings-search --query "dependency-resolver" --limit 5` | 0 | no result |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python - <<'PY'` (F-07 graph + HTTP mocks) | 0 | matrix in A1-4 |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python - <<'PY'` (F-08 URL table) | 0 | matrix in A1-5 |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python - <<'PY'` (F-14 temporary Git table) | 0 | matrix in A1-6 |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python - <<'PY'` (F-16 freeze table) | 0 | matrix in A1-7 |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python - <<'PY'` (PEP 440 intersection table) | 0 | matrix in A1-8 |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python -m pip check` | 1 | expected environment limitation: the audit venv has no `pip` module |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/uv pip check --python /Users/mac/dev/frappe-bench/.orchestration/venv/bin/python` | 2 | first attempt could not initialize the sandboxed default cache at `/Users/mac/.cache/uv` |
| `UV_CACHE_DIR=/tmp/r5-uv-cache /Users/mac/dev/frappe-bench/.orchestration/venv/bin/uv pip check --python /Users/mac/dev/frappe-bench/.orchestration/venv/bin/python` | 0 | 36 packages checked; all compatible |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/bench --help` | 0 | CLI help rendered |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/bench --version` | 0 | `5.0.0-dev` |
| `PYTHONDONTWRITEBYTECODE=1 /Users/mac/dev/frappe-bench/.orchestration/venv/bin/pytest -q -p no:cacheprovider bench/tests/test_completions.py` | 0 | `17 passed, 27 subtests passed in 3.79s` |
| `PYTHONDONTWRITEBYTECODE=1 /Users/mac/dev/frappe-bench/.orchestration/venv/bin/pytest -q -p no:cacheprovider bench/tests/test_utils.py::TestUtils::test_app_utils bench/tests/test_utils.py::TestUtils::test_ssh_ports` | 0 | `2 passed in 0.07s`; confirms the narrow existing URL cases still pass |
| `curl -s https://api.github.com/repos/frappe/frappe/git/ref/heads/<branch>` for `version-15`, `version-16`, and `develop` | 0 | sampled the 2026-07-21 branch tips and resolved them to the three immutable SHAs in A1-8 |
| `curl -s https://raw.githubusercontent.com/frappe/frappe/<sha>/pyproject.toml` for the three A1-8 SHAs | 0 | verified the pinned Click constraints directly from official repository content |
| `git --version` | 0 | `git version 2.50.1 (Apple Git-155)` |
| `uname -srm` | 0 | `Darwin 25.5.0 arm64` |
| `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python --version` | 0 | `Python 3.14.5` |

Two F-14 harness corrections are not product conclusions: the first direct-API attempt was run outside the temporary Bench cwd and exposed `pull_apps`' cwd-dependent `get_remote(app)` call at `bench/app.py:1019`; the second needed the CLI's normal logging setup, so the final harness changed into the temporary Bench and mocked only `logger.log`. The final branch control then succeeded, while both detached modes still failed at `git symbolic-ref` with rc 1.

## A1-12 NOT TESTED, insufficient evidence, and unknowns

1. **NOT TESTED:** real private GitHub/GitLab/authenticated endpoints. Safe mocks prove the local error handling, but provider-specific status/body behavior was not exercised and no credentials were used.
2. **NOT TESTED:** real clone/install through every F-08 URL on external servers. Parsing is directly exercised, but network clone authentication and server behavior are outside this audit.
3. **NOT TESTED:** Linux, Windows, and non-Apple Git. The parser/matcher defects are pure Python; the temporary Git update matrix ran only on the environment recorded above.
4. **NOT TESTED:** Click 8.3.x/8.4.x executing Bench. Those releases are outside the audited Bench constraint. Do not infer runtime compatibility from the PEP 440 intersection table.
5. **NOT TESTED:** a full same-environment package installation of pinned Frappe snapshots `f33ac3f`/`bab93dc` plus audited Bench snapshot `6dbfd02`. Their disjoint constraints prove resolver unsatisfiability, but no network resolver operation was attempted.
6. **INSUFFICIENT EVIDENCE / policy required:** whether `bench update` should skip immutable pins, refresh a tag object without moving the checkout, or require an explicit switch. Current behavior supports none of these cleanly.
7. **INSUFFICIENT EVIDENCE:** arbitrary app-folder to Python-distribution aliases for F-16. PEP 503 normalization handles punctuation/case, not a genuinely different declared project name.
8. **NOT TESTED:** nested Git namespaces, URL query/fragment handling, percent-encoded paths, IPv6 zone identifiers, and Windows local paths. A structured parser should define these explicitly.
9. The Frappe snapshots in A1-8 are immutable, but they represent branch tips sampled only on the stated date. Constraints at every other branch state, earlier or later, and release policy remain outside this audit.

## A1-13 Final assessment

F-07, F-08, F-14, and F-16 are reproducible defects at the audited base. F-07 has the largest compound impact because it combines silent dependency loss, unbounded recursion, duplicate discovery, and incorrect shared-dependency ordering. F-08 breaks metadata and dotted-repository installation across valid Git URL forms. F-14 makes immutable checkouts incompatible with update and loses their identity. F-16 selects the wrong app set from ordinary freeze output.

F-17 needs precise wording: no Click 8.2.1 Bench runtime failure was found, and the local package set/tests pass. The constraint is nevertheless a real hard resolver conflict for same-environment co-installation of audited Bench snapshot `6dbfd02` with commit-pinned Frappe snapshots `f33ac3f`/`bab93dc`. No conclusion is made about any other Frappe branch state. The remediation depends on which installation topology the project promises to support.
