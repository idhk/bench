# R2 — destructive path investigation

## R2-1. Scope, baseline, and safety boundary

- Assigned defects: **F-02, F-03, F-06, F-15**.
- Baseline: `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` (`origin/develop`).
- Investigation branch: `audit/r2-destructive-paths`.
- Investigation mode: production code was read only. This report is the only repository artifact in the investigation diff. At retry handoff, the branch and HEAD matched the assignment, but this report already existed as an untracked file; the retry reviewed and amended that file rather than deleting or replacing another artifact.
- Fresh destructive probes ran only through pytest's `tmp_path`. A guard canonicalized each temporary root and candidate, asserted the candidate was strictly beneath that root, and ran immediately before every real delete or move sink. F-02's final delete and crontab teardown remained mocked. The temporary probe module was removed after the run and was never added to the worktree.
- No real Bench, home directory, `/`, `/opt`, system configuration, crontab, or production path was mutated. In the F-02 probe both crontab removal and `shutil.rmtree` were mocked at the sink.
- No reusable attack payload, secret, credential, or real deployment path is included, in accordance with A13.

Evidence status used below:

- `CONFIRMED`: static call chain plus a harmless local reproduction.
- `PARTIALLY CONFIRMED`: the Bench-owned boundary is proven, but behavior in a downstream component was not executed.
- `NOT TESTED`: deliberately excluded because it would touch a real/system path or require unrelated infrastructure.

## R2-2. Executive result

| ID | Status | Root cause | User-visible consequence |
|---|---|---|---|
| F-02 | **CONFIRMED** | `Bench.sites` lists the target Bench but tests each `site_config.json` relative to process cwd; `drop` then calls an unguarded `rmtree(self.bench.name)` without a second check. | A non-empty target Bench can be classified as empty when `bench drop PATH` is run outside that Bench, and deletion is dispatched. |
| F-03 | **CONFIRMED** | `init --ignore-exist` does not record whether the target predated the command or which entries this run created. Its exception handler recursively deletes `path` after confirmation. | Rollback deletes pre-existing empty or non-empty directories and their old files. After a confirmed rollback, the original initialization failure is swallowed and the CLI returns exit code 0. |
| F-06 | **CONFIRMED** | `App.remove()` builds `apps/<name>` and `archived/apps/...` relative to cwd, ignoring `self.bench.name` / `self.bench.cwd`. | Removing an app for Bench A while cwd is Bench B deletes or archives Bench B's same-named app and leaves Bench A unchanged. |
| F-15 | **CONFIRMED** for Bench-native config helpers; **PARTIALLY CONFIRMED** for forwarded Frappe commands | No shared site-name validator exists. Path helpers directly join the supplied site string, while `frappe_cmd()` forwards raw `sys.argv`. Some commands validate through `Bench.sites`; others do not. | Tail-slash aliases are accepted inconsistently. Bench-native helpers can follow absolute, parent, nested, or symlink paths instead of requiring a real direct child basename under the target `sites/`. Raw invalid values also cross the Bench/Frappe boundary unchanged; downstream Frappe behavior was not tested. |

All four items meet the evidence gate for their Bench-owned root causes. F-02 and F-03 remain private-disclosure items under A13.

## R2-3. Path-base model

### R2-3.1 Bench object has two competing path representations

`bench/bench.py:60-72`, `Bench.__init__`:

- `self.name = path` preserves the raw caller argument.
- `self.cwd = os.path.abspath(path)` makes an absolute but not canonical (`realpath`) value.
- `self.exists = is_bench_directory(self.name)` is calculated once at construction.
- most later file paths use raw `self.name`, not `self.cwd`.

Consequences:

1. relative `self.name` can change meaning after `chdir`;
2. neither representation resolves symlinks;
3. cached `Bench` instances retain a stale `exists` value;
4. no device/inode identity is retained for revalidation before destruction.

### R2-3.2 Core defect path bases

| Defect | Source / decision | Sink | Actual base |
|---|---|---|---|
| F-02 | `bench/commands/make.py:111-125` `drop(path)` → `bench/bench.py:97-102` `Bench.sites` | `bench/bench.py:554-562` `BenchTearDown.dirs` | list operation uses target argument; config existence check uses cwd; final delete uses raw argument |
| F-03 | `bench/commands/make.py:70-108` `init(...)` | `shutil.rmtree(path)` | raw CLI parameter interpreted against the then-current cwd |
| F-06 | `bench/bench.py:126-139` → `BenchApps.remove` at `323-326` → `App.remove` at `bench/app.py:209-226` | `rmtree`, `os.remove`, or `shutil.move` | cwd only; target Bench is ignored |
| F-15 | `bench/config/site_config.py:7-24` and callers; `bench/cli.py:198-201` | config file open/write or `os.execv` | raw `site` component joined to `bench_path`, or forwarded unchanged |

## R2-4. Defect evidence

### R2-4.1 F-02 — wrong cwd in `bench drop PATH`

Precise call chain:

1. `bench/cli.py:103-113` explicitly permits `drop` outside a Bench.
2. `bench/commands/make.py:111-125`, `drop(path)`, creates `Bench(path)`, checks `bench.exists`, checks `bench.sites`, then calls `bench.drop()`.
3. `bench/bench.py:97-102`, `Bench.sites`, correctly lists `os.path.join(self.name, "sites")` but then checks `os.path.join("sites", path, "site_config.json")`. The second path has no target-Bench prefix.
4. `bench/bench.py:115-117`, `Bench.drop`, performs backup teardown and directory teardown with no repeated emptiness or identity check.
5. `bench/bench.py:554-562`, `BenchTearDown.dirs`, calls `shutil.rmtree(self.bench.name)` directly.

The defect is deterministic: from an external cwd with no matching `sites/<name>/site_config.json`, a target Bench containing a valid site produces `Bench(target).sites == []`.

Harmless reproduction matrix (delete sink mocked; crontab sink mocked):

| Target argument form | Target contains `sites/site-a.local/site_config.json` | `Bench.sites` result | recursive delete dispatched |
|---|---:|---|---:|
| absolute | yes | `[]` | yes |
| relative | yes | `[]` | yes |
| contains `..` | yes | `[]` | yes |
| trailing `/` | yes | `[]` | yes |
| leaf symlink to Bench | yes | `[]` | yes |
| ancestor symlink in path | yes | `[]` | yes |

A second controlled observation placed a same-named site under cwd; the same target then returned `['site-a.local']`. That proves classification depends on cwd contents, not only on target contents.

Symlink behavior of the current Python runtime was separately verified inside the temporary root:

- `shutil.rmtree(leaf_symlink)` raises `OSError` and preserves the referent;
- `shutil.rmtree(ancestor_symlink / "nested")` follows the ancestor link and deletes the referent directory.

Therefore a leaf link happens to fail closed in this runtime, but an intermediate-link path is not protected. The implementation contains no explicit symlink policy and must not rely on this runtime detail.

Additional hazards:

- `Bench.exists` is a construction-time snapshot; there is no pre-delete revalidation.
- the object is `lru_cache`-decorated, so aliases of one path and stale state can coexist.
- `remove_backups_crontab` runs before the directory sink; validation should happen before any teardown side effect.

Required pre-delete assertions for `drop`:

1. canonicalize the target exactly once and preserve its identity (`st_dev`, `st_ino`, kind);
2. reject a filesystem root, the user's home directory itself, a symlink leaf, and any symlink ancestor unless an explicit documented policy allows it;
3. verify the target is still the same Bench immediately before any teardown;
4. enumerate sites only beneath `target/sites`, without cwd joins and without following escaping symlinks;
5. perform a second independent non-empty check inside `Bench.drop()` immediately before teardown;
6. perform validation before removing crontab entries;
7. pass the already-validated canonical path to `rmtree`, never the raw argument;
8. if revalidation differs or is indeterminate, stop with non-zero status and do not delete.

### R2-4.2 F-03 — rollback destroys pre-existing content

Precise call chain:

1. `bench/commands/make.py:70-72` blocks an existing target only when `ignore_exist` is false. It records no `existed_before` state.
2. `bench/utils/system.py:62-75` begins initialization with `Bench.setup.dirs`, logging, environment setup, config, and patches.
3. `bench/bench.py:343-348`, `BenchSetup.dirs`, uses `exist_ok=True` both for the root and standard subdirectories, erasing any ownership distinction.
4. `bench/commands/make.py:94-108` catches a broad `Exception`; after a positive rollback confirmation it calls `shutil.rmtree(path)` whenever the path currently exists.
5. The original exception is not re-raised after rollback, so Click reports success.

Controlled rollback results with initialization failure injected before external setup:

| Scenario | Existed before command | Confirmation | Result on current code |
|---|---:|---|---|
| existing empty directory | yes | yes | root removed; exit 0 |
| existing non-empty directory with sentinel | yes | yes | root and sentinel removed; exit 0 |
| new directory created by injected init | no | yes | new root removed; exit 0 (this deletion scope is appropriate) |
| existing directory with sentinel | yes | no / `click.Abort` | root and sentinel preserved; exit 1 |

Path-form results for an existing directory with a sentinel:

| Argument form | Exit | Existing target after rollback | Sentinel after rollback |
|---|---:|---:|---:|
| absolute | 0 | no | no |
| relative | 0 | no | no |
| contains `..` | 0 | no | no |
| trailing `/` | 0 | no | no |
| leaf symlink | 1 (`OSError`) | yes | yes |
| ancestor symlink | 0 | no | no |

The leaf-symlink exception masks the injected initialization error. The ancestor-symlink form deletes the referent because the leaf itself is a normal directory after traversal.

Rollback ownership conclusion: **there is no distinction at all between old entries and entries created by this invocation**. There is also no before-image for files that an init stage overwrites, no lock, no journal, no crash recovery state, and no identity check against path replacement.

Minimum immediate safety rule:

- Capture `root_existed_before = os.path.lexists(path)` before initialization.
- If true, rollback must never recursively remove the root.
- If false, whole-root removal is allowed only after canonical-path, ownership-marker, and identity revalidation.
- Always return a non-zero result for the initialization failure, even when rollback succeeds.

This closes the P0 whole-tree loss but is not a complete transactional rollback. A full journal design appears in R2-7.

### R2-4.3 F-06 — `App.remove()` ignores target Bench

Precise call chain:

1. `bench/bench.py:126-139`, `Bench.uninstall`, constructs `App(app, bench=self, ...)`.
2. `bench/bench.py:323-326`, `BenchApps.remove`, invokes `app.remove(no_backup=...)`.
3. `bench/app.py:209-226`, `App.remove`, sets `active_app_path = os.path.join("apps", self.app_name)`.
4. With `no_backup=True`, lines 213-216 delete that cwd-relative path.
5. With backup enabled, lines 219-225 also derive both archive lookup and move destination from cwd.
6. Neither branch reads `self.bench`, even though the caller supplied the target Bench.

Controlled two-Bench result:

- Target Bench A and cwd Bench B each contained `apps/demo` with distinct sentinel content.
- Calling `App.remove(no_backup=True)` for an `App` bound to A preserved A's sentinel and deleted B's app.
- Calling archive mode for A preserved A and moved B's app into B's `archived/apps/...`.

The wrong-cwd deletion reproduced for an absolute target, relative target, target containing `..`, target ending in `/`, and a symlink target. All candidates were beneath the temporary root.

Symlink-specific observations inside the temporary root:

- if `apps/demo` itself is a symlink, the current `islink` branch unlinks only the leaf and preserves its referent;
- if cwd's `apps` directory is a symlink, `apps/demo` is not a leaf symlink and `rmtree` deletes the referent subtree.

Related destructive paths in the same module:

- `bench/app.py:343-344`, `get_app_path`, derives a path from raw `self.bench.name`; `get_cached` deletes it at lines 368-370 and 385-392. A relative Bench name can change meaning after `chdir`.
- `bench/app.py:805-856`, `install_resolved_deps`, deletes `check_existing_dir(bench_path, repo_name)` after a prompt; it also lacks canonical containment and component validation.

These related sites should receive the shared SafePath treatment, but the minimal F-06 commit should first anchor `App.remove` to the target Bench and avoid unrelated app/dependency refactors.

Required pre-delete assertions for app removal:

1. derive `bench_root` from a canonical target Bench, not cwd;
2. require `app_name` to be exactly one validated component, never absolute and never containing a separator or `..`;
3. resolve/check the candidate beneath `bench_root/apps` immediately before action;
4. reject symlink ancestors; if the app leaf is a symlink, unlink only the leaf under an explicit policy;
5. derive archive source, archive root, collision lookup, and destination from the same `bench_root`;
6. ensure `bench_root/archived/apps` exists without following an escaping link;
7. log canonical target-relative paths so the message describes the actual Bench affected.

### R2-4.4 F-15 — site name is not a validated basename

Bench-native entry points:

- `bench/commands/utils.py:44-77`: `set-nginx-port`, `set-ssl-certificate`, `set-ssl-key`, `set-url-root`.
- `bench/commands/setup.py:326-374`: add/remove/sync domain commands.
- `bench/commands/setup.py:158-182` and `bench/config/lets_encrypt.py:18-23`: Let's Encrypt site argument.

Path construction and forwarding:

- `bench/config/site_config.py:7-24` directly joins `bench_path`, `sites`, raw `site`, and `site_config.json` for read/write.
- `bench/config/site_config.py:51-59` has a membership check for some setters, but it depends on the cwd-broken `Bench.sites`; other helpers (`set_url_root`, add/remove/sync domain) do not perform that check.
- `bench/config/site_config.py:94-113`, `sync_domains`, additionally hard-codes `bench_path="."` on write at line 111, creating another cwd dependency.
- `bench/cli.py:198-201`, `frappe_cmd`, forwards `sys.argv[1:]` unchanged after changing into `sites/`.

A controlled config-write matrix called `set_url_root` against files inside one temporary root:

| `site` form | Current behavior |
|---|---|
| direct basename | writes direct site config |
| basename plus trailing `/` | writes the same direct site config; alias accepted |
| `..` component | writes a sibling path outside `sites/` |
| absolute path | the absolute component discards the intended Bench/site prefix |
| symlink direct child | follows the link and writes its referent |
| embedded separator | writes a nested path rather than a direct site basename |

The probe used only temporary files. It demonstrates a boundary violation, not an external deployment exploit.

A separate mock of `os.execv` showed that trailing-slash, parent, and absolute values are forwarded byte-for-byte in the generated Frappe argv. Whether every downstream Frappe version accepts or rejects those values is **NOT TESTED** and must not be claimed here.

Compatibility constraint: Bench itself uses the reserved selector `all` at `bench/bench.py:481` and `bench/utils/bench.py:633-639`. A strict filesystem-site validator cannot be blindly applied to all forwarded `--site` values. Use two explicit APIs:

```python
def validate_site_basename(site: str, *, bench_root: Path) -> str:
    """Return a real direct site basename or raise ValidationError."""

def validate_frappe_site_selector(
    site: str,
    *,
    bench_root: Path,
    allow_all: bool = False,
) -> str:
    """Validate a direct site; optionally accept the exact reserved selector 'all'."""
```

Do not "fix" tail slashes by stripping them. Reject aliases, absolute paths, `.`, `..`, path separators, NUL, missing sites, and escaping symlinks. If maintainers intentionally support symlinked site directories, only an in-root referent should be considered, and that compatibility decision needs an explicit test and documentation.

## R2-5. Production filesystem mutation inventory

The inventory below comes from a source scan for `rmtree`, `unlink`, `remove`, `rename`, `move`, and `rmdir`, plus process-issued `rm`, followed by manual classification. Line numbers are at the baseline commit.

| Location / function | Operation | Path base and guard | Assessment |
|---|---|---|---|
| `bench/commands/make.py:108` `init` | `shutil.rmtree(path)` | raw parameter; only current `exists` check | **F-03 core** |
| `bench/bench.py:562` `BenchTearDown.dirs` | `shutil.rmtree(self.bench.name)` | raw Bench argument; no local guard | **F-02 sink** |
| `bench/app.py:214` `App.remove` | `shutil.rmtree(active_app_path)` | cwd-relative `apps/<app>`; leaf is checked not-symlink | **F-06 core** |
| `bench/app.py:216` `App.remove` | `os.remove(active_app_path)` | cwd-relative; leaf-symlink branch | **F-06 core** |
| `bench/app.py:225` `App.remove` | `shutil.move(active, archived)` | both cwd-relative | **F-06 core** |
| `bench/app.py:370,392` `App.get_cached` | `shutil.rmtree(app_path)` | `Path(self.bench.name)/apps/<app>`; raw Bench name may be relative | related hardening |
| `bench/app.py:425` `App.set_cache` | `cache_path.rename(hashed_path)` | both under Bench user cache returned by helper | cache-scoped; no containment recheck |
| `bench/app.py:605` `remove_unused_node_modules` | `shutil.rmtree(node_modules)` | descendant discovered by iteration; symlink checks are implicit only | related hardening |
| `bench/app.py:856` `install_resolved_deps` | `shutil.rmtree(path_to_app)` | raw `bench_path/apps/repo`; user confirmation | related hardening |
| `bench/app.py:1107` `unlink_no_throw` | `path.unlink(missing_ok=True)` | caller-supplied `Path`; catches every exception | current callers are cache paths; out of assigned fixes |
| `bench/utils/app.py:281` `get_app_name` | `os.rename(source, dest)` | `apps_path` is absolute; folder and package names are not containment-validated | adjacent package-metadata risk; not reproduced |
| `bench/utils/bench.py:246-247` `migrate_env` | `os.rename`, then `shutil.move` | all paths derived from cwd Bench | cwd by command design; not in assigned defects |
| `bench/utils/bench.py:765` `cache_remove` | `item.unlink(missing_ok=True)` | iterated entry under user cache; suffix/name filter | cache-scoped |
| `bench/utils/bench.py:799` `cache_clear` | `shutil.rmtree(cache_path)` | helper-derived user cache directory | cache-scoped; not tested against home |
| `bench/utils/bench.py:542` `clone_apps_from.setup_app` | `subprocess.check_output(["rm", "-rf", app + ".egg-info"], cwd=app_path)` | command argument is one suffix-derived relative name; cwd is target app path | process-issued delete; clone/update scope, not dynamically tested |
| `bench/config/production_setup.py:101,110` `disable_production` | `os.unlink` | derived system config path; only if leaf is symlink | system path; **NOT TESTED** |
| `bench/config/production_setup.py:159` `remove_default_nginx_configs` | `os.unlink` | fixed system paths after existence check | system path; **NOT TESTED** |
| `bench/config/systemd.py:292` `_delete_symlinks` | `exec_cmd("sudo rm ...")` | fixed `/etc/systemd/system` anchor plus Bench-derived unit names | privileged system path; **NOT TESTED** |
| `bench/patches/v5/update_archived_sites.py:41,46` `execute` | `Path.rename`, `os.rmdir` | raw `bench_path`; function changes cwd after constructing paths | migration-specific; separate review recommended |
| `bench/utils/system.py:211-215` `setup_fonts` | four `os.rename`, one `shutil.rmtree` | fixed `/etc`, `/usr/share`, and `/tmp/fonts` paths | privileged system path; **NOT TESTED** |
| `easy-install.py:55,57` `clone_frappe_docker_repo` | imported `move`, `os.remove` | cwd-relative fixed names | Easy Install scope; **NOT TESTED** |
| `easy-install.py:938` module main | `shutil.rmtree(get_frappe_docker_path())` | `cwd/frappe_docker`; `--force-pull`; ignores errors | Easy Install / R6 scope; **NOT TESTED** |

AST matches that are not filesystem sinks:

- list removals at `bench/app.py:655`, `bench/bench.py:205,289,326`, `bench/config/site_config.py:88`, and `bench/config/lets_encrypt.py:157`;
- crontab object removal at `bench/config/lets_encrypt.py:109`;
- dispatch calls to `App.remove` / `BenchApps.remove` at `bench/app.py:776` and `bench/bench.py:134,325`.

Existing test-only destructive calls were excluded from the production table. Notably, `bench/tests/test_utils.py:48-100` uses a fixed `./sandbox` and deletes it, while `bench/tests/test_base.py:32-53` tears down integration benches. New regression tests must not copy those patterns; use `tmp_path` and explicit containment assertions.

## R2-6. SafePath design (proposal only)

The model should separate arbitrary root arguments from single-component children; one permissive helper would recreate the current ambiguity.

```python
@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int
    mode: int


@dataclass(frozen=True)
class SafePath:
    anchor: Path          # canonical, trusted containment root
    path: Path            # canonical candidate
    identity: FileIdentity | None
    allow_anchor: bool = False

    @classmethod
    def root_argument(
        cls,
        raw: Path | str,
        *,
        must_exist: bool = True,
        reject_symlink_components: bool = True,
    ) -> "SafePath": ...

    @classmethod
    def child_component(
        cls,
        anchor: Path | str,
        component: str,
        *,
        must_exist: bool = True,
        allow_leaf_symlink: bool = False,
    ) -> "SafePath": ...

    def revalidate(self) -> None: ...
    def unlink_leaf(self) -> None: ...
    def remove_tree(self) -> None: ...
```

Required invariants:

1. `anchor` is resolved first and retained as an absolute canonical path.
2. `child_component` rejects empty, `.`, `..`, absolute, NUL, `os.sep`, and `os.altsep` values before joining.
3. canonical candidate must be strictly below `anchor`, except an explicitly authorized root operation with `allow_anchor=True`.
4. walk with `lstat`; reject symlink ancestors. A permitted leaf symlink can only go through `unlink_leaf`, never `remove_tree`.
5. deny deletion of `/` and of the user's home directory itself. Do not categorically deny a specific child under `/opt`; a legitimate Bench may live there, but it still needs a valid Bench signature and identity checks.
6. capture type, device, and inode after validation; compare them again immediately before mutation.
7. if the target is missing, replaced, changes type, escapes, or becomes indeterminate, abort rather than retrying a broader path.
8. filesystem actions accept `SafePath`, not a raw string. Logging uses a safe display value relative to the anchor.
9. `Bench.drop` additionally requires a fresh Bench signature and non-empty-site check at the sink.
10. tests may construct `SafePath` only after asserting both temporary root and candidate containment.
11. A path-string identity recheck alone does not close ancestor-swap races. Destructive implementations should prefer descriptor-relative traversal (`openat`/`dir_fd`, `O_NOFOLLOW`, and same-directory operations) where supported; on platforms without equivalent primitives, fail closed when component identity cannot be held stable and document the residual race.

For a Bench root argument, relative, absolute, and `..` spellings may all legitimately identify the same directory; canonicalize them to one identity rather than treating string form as authority. In contrast, an app or site is a namespace component and must be a single basename.

## R2-7. Rollback journal design (proposal only)

### R2-7.1 Journal state

Create an exclusive, same-filesystem journal under the target parent, with mode `0700`, before init mutates anything. Persist updates using a same-directory temp file, `fsync`, and `os.replace`; also `fsync` the directory. Suggested state:

```python
@dataclass
class RollbackJournal:
    transaction_id: str
    target: SafePath
    root_existed_before: bool
    root_identity: FileIdentity | None
    entries: list[JournalEntry]
    phase: Literal["prepared", "running", "failed", "rolling_back", "complete", "abandoned"]


@dataclass
class JournalEntry:
    operation: Literal["created_file", "created_dir", "created_symlink", "replaced_file"]
    relative_path: str
    created_identity: FileIdentity | None
    before_image: str | None
```

### R2-7.2 Ownership rules

- Acquire a per-target initialization lock so snapshot attribution is not confused by another init.
- Before every stage, identify pre-existing paths that the stage may replace and save same-filesystem before-images with metadata. Never hard-link a before-image that will then be truncated through the shared inode.
- Record every newly created path. External tools such as virtualenv and git create large trees; either run them in a new staging root, or take pre/post snapshots while holding the exclusive target lock and journal only additions. If ownership cannot be proven, leave the entry in place rather than deleting it.
- Store relative paths only; reconstruct through `SafePath.child_component`-style containment and revalidate identity during rollback.
- Roll back in reverse order:
  - unlink created regular files and leaf symlinks only if identity matches;
  - remove created directories with `rmdir` only after their journaled children are gone and only if empty;
  - restore replaced files from before-images using atomic replace;
  - stop and report an incomplete rollback if an unexpected or identity-mismatched entry appears.
- If the root existed before init, **never** call `rmtree(root)`.
- If the root did not exist, whole-root deletion is permitted only when the root inode and transaction ownership marker still match, there are no symlink ancestors, the canonical parent is unchanged, and no unowned entry is present.
- A declined rollback marks the journal `abandoned`, preserves all state, reports the journal and partial Bench location, and exits non-zero.
- A successful rollback still re-raises or wraps the original init failure so the CLI exits non-zero.

### R2-7.3 Safer staging option

For a brand-new Bench, initialization in a uniquely named sibling staging directory followed by an atomic rename is simpler and safer than journaling every generated virtualenv/git entry. For an existing directory accepted by `--ignore-exist`, automatic rollback should be conservative: journal explicit additions and before-images, never recursively clean the pre-existing root, and preserve anything whose ownership is uncertain.

Accurate messages should distinguish:

- “Removing the newly created Bench directory …” for a root absent at start;
- “Removing N entries created by this init; preserving the pre-existing root and files …” for an existing root;
- “Rollback incomplete; unexpected entries were preserved …” when identity or ownership cannot be proved.

## R2-8. Minimum regression tests

Every destructive test below must print its `tmp_path`, assert `tmp_path.resolve()` is the intended temporary root, and assert the candidate's canonical path is beneath it before invoking the operation.

### R2-8.1 F-02 tests

Suggested file: `bench/tests/test_bench_paths.py` (I2 ownership with `bench/bench.py`).

1. `test_sites_are_discovered_from_target_bench_not_cwd`
   - target has a real site; cwd is an unrelated `tmp_path` child;
   - assert `Bench(target).sites == [site]`.
2. `test_drop_outside_target_refuses_nonempty_bench`
   - invoke `drop` with an absolute and relative target;
   - mock crontab removal and `rmtree`;
   - assert `ValidationError`, non-zero CLI result, and no sink call.
3. `test_drop_rechecks_sites_at_destructive_sink`
   - arrange a site to appear after the first command-layer check;
   - assert the sink-level check stops teardown.
4. Parameterized root forms: absolute, relative, normalized `..`, trailing slash, leaf symlink, ancestor symlink. Specify acceptance/rejection explicitly; all accepted forms must converge on one canonical identity.
5. `test_drop_rejects_replaced_target_identity` to cover the check/use window without races by replacing the temporary target between validation and sink.

Old code fails tests 1-3: it reads cwd sites and dispatches `rmtree`.

### R2-8.2 F-03 tests

Suggested file: `bench/tests/test_init_rollback.py` (I3 ownership with `bench/commands/make.py`).

1. `test_init_rollback_preserves_preexisting_files` using the sentinel required by A7-3.
2. `test_init_rollback_preserves_preexisting_empty_root`.
3. `test_init_rollback_removes_only_entries_created_this_run`.
4. `test_init_rollback_removes_wholly_new_root`.
5. `test_declined_rollback_preserves_partial_state_and_exits_nonzero`.
6. `test_successful_rollback_still_reports_original_failure_nonzero`.
7. Symlink cases: reject a leaf target symlink before init; reject an ancestor symlink or prove a documented safe policy. Never assert runtime `rmtree` behavior as the guard.
8. Identity mismatch: replace a journaled created entry before rollback and assert it is preserved with an explicit incomplete-rollback error.

The existing code fails tests 1, 2, 3, and 6.

### R2-8.3 F-06 tests

Suggested file: `bench/tests/test_app_paths.py` (I4 ownership with `bench/app.py`).

1. `test_app_remove_uses_bound_bench_not_cwd` with two temporary Benches and distinct sentinels.
2. Same test with `no_backup=False`; assert the target app moves under the target Bench archive and cwd is unchanged.
3. Parameterize target Bench as absolute, relative, normalized `..`, and trailing slash; the result must remain anchored to the same canonical Bench.
4. Reject a target Bench with an escaping ancestor symlink, or document/test an alternative policy.
5. `test_app_remove_unlinks_leaf_symlink_without_following_it`.
6. `test_app_remove_rejects_non_basename_app_name`.

The current code fails tests 1-3 by mutating cwd.

### R2-8.4 F-15 tests

Suggested file: `bench/tests/test_site_paths.py`.

1. Accept a real direct basename with a regular `site_config.json`.
2. Reject `site/`, absolute input, `.`, `..`, parent traversal, embedded `/`, embedded alternate separator where applicable, NUL, a missing site, and an escaping site symlink.
3. Assert every Bench-native site config mutator uses the same validator.
4. Mock `os.execv` and assert an invalid forwarded `--site` or `-s` value is rejected before process replacement.
5. Assert the exact reserved selector `all` remains accepted only for APIs that explicitly set `allow_all=True`; it must never be accepted by filesystem config mutators.

Current code accepts all tested path forms in `set_url_root` and forwards invalid values unchanged.

## R2-9. Suggested repair files and ownership boundaries

| Defect | Primary repair files | Test files | Coordination |
|---|---|---|---|
| F-02 | `bench/bench.py` | new focused Bench path/drop tests | I2 owns `bench/bench.py`; perform validation before backup teardown |
| F-03 | `bench/commands/make.py`; shared journal/SafePath helper only if I0 provides it | new init rollback tests | I3 must not widen into Bench/App refactors |
| F-06 | `bench/app.py` | new App path tests | I4 owns `bench/app.py`; use canonical target Bench root |
| F-15 | shared path/site validator, `bench/config/site_config.py`, relevant site command entry points | new site path tests | `bench/cli.py` is I1-exclusive under A7; I6 should provide a small reviewed patch or coordinate integration rather than edit it concurrently |

Do not modify in this batch:

- process runner / shell invocation code (R1/I0/I5 scope);
- CLI secret logging and root policy beyond the coordinated F-15 forwarding hook (R3/I1 scope);
- state manifests, freeze, locks, or excluded apps (R4/I2 scope);
- dependency resolution, Git URL parsing, or detached HEAD behavior (R5/I4 scope);
- Easy Install force-pull deletion (R6/I7 scope);
- fonts, nginx system paths, cache policy, or archived-sites migration merely because they appeared in the inventory.

Avoid a global behavior change to `Bench.name` without compatibility review; introduce/use a canonical destructive root while preserving public display/API semantics as needed.

## R2-10. Commands and fresh evidence

Commands ran from the dedicated worktree. `$ORCH_PY` below denotes the orchestrator test interpreter at `.orchestration/venv/bin/python`.

| Command / probe | Exit | Result |
|---|---:|---|
| `pwd; git branch --show-current; git rev-parse HEAD; git status --porcelain=v2 --branch` | 0 | correct dedicated worktree, branch, and exact baseline; retry handoff contained only the pre-existing untracked report |
| `$ORCH_PY -c` import/version check | 0 | Click 8.2.1, pytest 9.1.1 available |
| `$ORCH_PY -m pytest bench/tests --collect-only -q -p no:cacheprovider` | 0 | 36 tests collected; no focused tests for drop, rollback, target-bound App removal, or site validation |
| `$ORCH_PY -m pytest bench/tests/test_utils.py -k test_app_utils -q -p no:cacheprovider` | 0 | 1 passed, 3 deselected |
| `$ORCH_PY -m pytest /private/tmp/r2_safety_probe_test.py -q -p no:cacheprovider` | 0 | **30 passed** in 0.11s. Covered F-02's six path forms with both teardown sinks mocked; F-03 ownership, confirmation, five deleting path forms and leaf-link failure; F-06 five target forms, archive mode, leaf/ancestor links; F-15 six config path forms and unchanged forwarding; runtime leaf/ancestor `rmtree` mechanics. Every real delete/move passed a canonical `tmp_path` containment assertion first. Temporary probe removed after execution. |
| `rg` production mutation scan | 0 | enumerated Python API calls and the two process-issued `rm` sites; non-filesystem list/crontab removals manually excluded |
| `git diff --check` | 0 | report diff has no whitespace errors before finalization |

No full integration tests were run because existing init/teardown tests clone external repositories, can prompt for database credentials, and delete fixed working-directory paths; those are outside a read-only, temporary-root investigation.

## R2-11. Unknowns and handoff cautions

1. Downstream Frappe handling of invalid forwarded site values is **NOT TESTED**; only Bench's lack of validation/unchanged forwarding is proven.
2. Whether symlinked site directories are an intentionally supported compatibility feature is unknown. Escaping links must be rejected regardless.
3. Exact accepted Bench-root symlink policy needs a product/security decision. Current runtime leaf behavior is not an adequate guard.
4. `--ignore-exist`'s intended behavior for collisions with managed files is undocumented. The safe default is to refuse overwrite or retain a before-image, never delete the pre-existing root.
5. A full rollback journal around git/virtualenv subprocess output needs either staging or an exclusive-lock snapshot strategy; merely remembering `root_existed_before` closes the P0 root deletion but does not clean all current-run artifacts.
6. The production filesystem inventory identified adjacent concerns (`get_cached`, package-name rename, archived-sites patch, cache deletion), but they were not promoted to new confirmed defects without dedicated evidence and must not expand the four assigned fixes silently.
7. F-02 and F-03 details should be shared privately with maintainers. A public PR may include the fix and regression tests, but should not contain operational instructions for exploiting unpatched installations.

## R2-12. Final conclusion

- F-02, F-03, and F-06 are conclusively reproducible at the Bench boundary.
- F-15 is conclusively reproducible in Bench-native site configuration paths; unchanged forwarding is also proven, while downstream impact remains unknown.
- The minimum safe implementation sequence is: shared SafePath/site validation primitives, F-02 sink-level revalidation, F-03 ownership-aware rollback, F-06 target-root anchoring, then F-15 consistent basename enforcement with an explicit `all` selector exception only where required.
- No production code change is present in this investigation commit.
