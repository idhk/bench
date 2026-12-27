# Optional IDHK hardening for Bench

A normal install from this checkout uses upstream Bench. **Existing IDHK users must
select the optional build to retain the fork's protections.** This is a build-time
module. There is no startup hook or environment switch in upstream code.

## Enable and verify

Use a clean checkout, Git, Linux or macOS, and Python 3.11 or newer. Run from
the repository root. Choose unused sibling paths with an existing parent.

```sh
python3 -m venv ../venv-idhk
. ../venv-idhk/bin/activate
python plugins/idhk/prepare.py ../bench-idhk
python -m pip install ../bench-idhk 'pytest>=9,<10'
(cd .. && python -c 'import bench.cli, bench.utils.state')
bench --version
```

Use the installed executable outside either source tree. For the standalone
installer, use the prepared `../bench-idhk/easy-install.py` explicitly.
Preparing a tree never runs the installer or changes a live bench.

For a repeatable regression run, prepare a **new** sibling with the dependencies
already installed in the active environment.

```sh
python plugins/idhk/prepare.py ../bench-idhk-check --test
```

This runs the fork's 17 test files and targeted upstream tests for overwriting
resolved dependencies, the pnpm/yarn choice and batched Python installs.
The separate IDHK workflow checks both package builds on Python 3.12.

## Disable

Deactivate the IDHK environment and use a separate upstream installation.
The builds share the upstream distribution name, CLI and version. Keep their
wheels and environments separate. From the repository root, for example,

```sh
deactivate
python3 -m venv ../venv-upstream
. ../venv-upstream/bin/activate
python -m pip install .
(cd .. && python -c 'import importlib.util; assert importlib.util.find_spec("bench.utils.state") is None')
```

Switching executables does not undo writes to an existing site or app manifest.
Avoid concurrent writers from different installations. Back up existing state
before switching a live environment.

## Scope and maintenance

The common ancestor was `6dbfd02`. IDHK merged its hardening series in
`3cb7adf`. The integration commit `73b487e` joins it to upstream `09f251c`.
It is a reference for reviewing the combined behavior.

- `overlay/bench/utils/` contains the new process, Git URL, filesystem, path and
  state modules. The accompanying tests live in `overlay/bench/tests/`.
- `integration.patch` carries the edits to eight existing runtime files plus
  the upstream overwrite test. Bench has no single extension point for CLI
  dispatch, mutation ownership, rollback and the standalone installer.
  The patch applies only to a fresh copy. No upstream module is monkey-patched.
- With IDHK enabled, explicit rollback skips prompting but removes only owned,
  empty directories. Initialization errors still propagate. Overwrites with
  resolved dependencies use the same mutation token for state and removal.
  Worktree filtering, pnpm selection and batched uv installs follow upstream.
- `history/` preserves the original audit notes and test evidence. Paths and
  results there refer to the earlier fork. They are excluded from the build.

After an upstream sync, run the regression command against a fresh destination.
A rejected hunk or a new upstream file colliding with an overlay module stops
preparation. Reconcile changed call sites in a separate copy, review the diff
against the new upstream source, then regenerate the unified patch for existing
files only. Keep new files under `overlay/`. A clean patch application alone
does not establish compatibility.
