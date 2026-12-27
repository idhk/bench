# Final security verification evidence

## 1. Scope and authority

This document records the final verification supplied for the security repair set. It does not convert an unrun broad suite or an untested platform into passing evidence.

| Item | Value |
| --- | --- |
| Audited source (`BASE`) | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| Code under test | `f60f9d461ba82d60dc989ada91cee5bfae99d76f` |
| Local operating system | macOS 26.5.1, arm64 |
| Local Python | CPython 3.14.5 |
| Local Git | 2.50.1 |
| Final decision scope | P0/P1 security integration only; deferred P2/P3 work remains open |

The documentation commit after the code-under-test SHA changes only the four final evidence documents. Test outcomes below apply to the exact code SHA above.

## 2. Final explicit regression suite

The final lead run used the same complete 17-module list committed in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml):

```sh
python -m pytest \
  bench/tests/test_process_runner.py \
  bench/tests/test_files.py \
  bench/tests/test_paths.py \
  bench/tests/test_git_urls.py \
  bench/tests/test_exceptions.py \
  bench/tests/test_bench_git_boundaries.py \
  bench/tests/test_bench_paths.py \
  bench/tests/test_state_consistency.py \
  bench/tests/test_bench_app_mutation_owner.py \
  bench/tests/test_cli_security.py \
  bench/tests/test_init_rollback.py \
  bench/tests/test_app_git_boundaries.py \
  bench/tests/test_app_state_adapters.py \
  bench/tests/test_app_paths.py \
  bench/tests/test_dependency_resolution.py \
  bench/tests/test_app_git_urls.py \
  bench/tests/test_easy_install.py
```

Result at `f60f9d4`:

| Exit | Result | Duration | Notes |
| ---: | --- | ---: | --- |
| 0 | **498 passed, 9 warnings** | 7.82 s (7.91 s wall) | All warnings were the intentional `setup.py` deprecation warning exercised by compatibility fallback tests. |

The list is explicit and complete: every module named by the workflow is present above, and the run contains real assertions rather than collection-only checks, placeholder tests, or source-text pseudo-tests.

## 3. Focused and legacy checks

| Check | Command shape | Exit | Result |
| --- | --- | ---: | --- |
| Easy Install plus process/redaction boundaries | `python -m pytest bench/tests/test_easy_install.py bench/tests/test_process_runner.py` | 0 | **101 passed** |
| Shell-completion regression suite | `python -m unittest -v bench.tests.test_completions` | 0 | **17 tests; OK** in approximately 4.10 s |
| Legacy app-state node | `python -m pytest bench/tests/test_utils.py::TestUtils::test_app_states` | 0 | **1 passed** in 0.18 s |
| Changed-file Ruff | Ruff over Python files changed by `BASE..f60f9d4` | 0 | No changed-file lint error |
| CPython 3.14 syntax compile | `python3.14 -m py_compile` over changed production Python files | 0 | Passed |
| Real CPython 3.11 syntax compile | `python3.11 -m py_compile` over changed production Python files | 0 | Passed; this is **not** a Python 3.11 runtime suite |
| Workflow YAML parse | YAML parse of [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) | 0 | Passed |
| Patch whitespace | `git diff --check` | 0 | Passed |
| Code-head cleanliness | `git status --short` | 0 | Clean before the documentation-only change |

The production-file compile set can be reconstructed without local absolute paths:

```sh
git diff --name-only \
  6dbfd026e3cb4ccd26725baba08e1a6f48e81588..f60f9d461ba82d60dc989ada91cee5bfae99d76f -- \
  '*.py' ':!bench/tests/**'
```

Run that list with the intended interpreter's `-m py_compile`. Passing compilation proves that those source files compile under that interpreter; it does not resolve or import their dependencies and does not exercise runtime behavior, locks, subprocesses, or rollback.

## 4. Lint comparison

A full-tree Ruff run was not green at either endpoint. It reported **13 errors at `BASE` and the same 13 errors at `f60f9d4`**, so the security series introduced **0 new full-tree lint errors**. The correct interpretation is:

- changed-file Ruff: **PASS**;
- full-tree Ruff: **13 pre-existing errors, unchanged**;
- full-tree Ruff green: **not claimed**.

## 5. Offline distribution build

The build was reproduced at exact HEAD `f60f9d461ba82d60dc989ada91cee5bfae99d76f` with builder `uv 0.9.30 (ea4560831 2026-02-04)`. This command shape used an empty output directory and exited 0:

```sh
test "$(git rev-parse HEAD)" = f60f9d461ba82d60dc989ada91cee5bfae99d76f
uv --version
uv build --offline --sdist --wheel --out-dir "$DIST_DIR"
wc -c \
  "$DIST_DIR/frappe_bench-5.0.0.dev0.tar.gz" \
  "$DIST_DIR/frappe_bench-5.0.0.dev0-py3-none-any.whl"
shasum -a 256 \
  "$DIST_DIR/frappe_bench-5.0.0.dev0.tar.gz" \
  "$DIST_DIR/frappe_bench-5.0.0.dev0-py3-none-any.whl"
```

The artifacts were hashed after the build:

| Artifact | Size | SHA-256 |
| --- | ---: | --- |
| `frappe_bench-5.0.0.dev0.tar.gz` | 189542 bytes | `f723af8bc308c9c47ffaa1000f9358bc1a101067df0c3d58f00c585e2a9adb18` |
| `frappe_bench-5.0.0.dev0-py3-none-any.whl` | 252565 bytes | `352b9d4a9d5310ea170500e9599cbd7e3861dfdecffcfb6328861dcfcd3d2668` |

The wheel smoke used CPython 3.14.5 from an empty directory outside the checkout. With `WHEEL` resolved to the built wheel and `VERIFY_PYTHON` resolved to that interpreter, the command shape was:

```sh
PYTHONPATH="$WHEEL" "$VERIFY_PYTHON" -c \
  'import bench, bench.cli, bench.utils.files, bench.utils.state; assert ".whl/bench/__init__.py" in bench.__file__; print(bench.__file__)'
```

It exited 0 and printed a `bench.__file__` located inside the wheel. No local temporary path is part of this evidence record.

This build proves that the repository can produce both distribution formats from the available offline environment and that the security modules are packaged in the wheel. It is not an installation test against every supported Python or operating system.

## 6. Deliberately unrun or unavailable checks

| Check | Status | Reason and consequence |
| --- | --- | --- |
| Entire repository `pytest` suite | **NOT RUN** | The official legacy suite includes network access, external services, and fixed destructive paths. It must not be described as green. |
| Full `pre-commit` run | **NOT TESTED** | Required hooks were unavailable without network access. |
| Python 3.10 runtime and rollback fallback | **NOT TESTED / P2 gap** | Project metadata permits Python 3.10, but the final run did not provide that interpreter/runtime path. |
| Native Windows `msvcrt` locking | **NOT TESTED / P2 gap** | The Windows implementation exists, but no native Windows process exercised it. |
| Native older Git executable | **NOT TESTED** | Rejection and compatibility behavior were simulated; the local executable was Git 2.50.1. |
| Docker/Compose and interactive TTY | **NOT TESTED** | No final Docker daemon or TTY integration run was performed. |
| Network/service integrations | **NOT TESTED** | The focused suite intentionally avoids real network, database, Redis, and service dependencies. |
| External plugins | **NOT TESTED** | Dynamic plugin command/option behavior was outside the final local suite. |

These limitations are compatibility inputs, not hidden test failures. See the [compatibility matrix](compatibility-matrix.md) for their user-facing consequences.

## 7. Reviewer gates

| Gate | Final disposition | Evidence boundary |
| --- | --- | --- |
| C1 — correctness/security | **GO for private maintainer review within the tested P0/P1 scope** | No open admitted/confirmed P0/P1 blocker. F-18 remains closed pending evidence. F-11's final disposition remains deferred P2 rather than escalated P1; F-10 through F-16 partial/deferred backlog and F-17/F-18 policy/evidence status are enumerated in the [security fix matrix](security-fix-matrix.md). Review of the admitted P0/P1 integration additionally found two pre-existing P2 gaps: package-inventory errors still become empty app sets in [`bench/bench.py`](../bench/bench.py), and clone/install failure can escape manifest publication in [`bench/app.py`](../bench/app.py). |
| C2 — regression quality | **GO for private maintainer review within the tested P0/P1 scope** | No pseudo-tests; the explicit 17-module CI list is complete. Python 3.10 runtime/rollback fallback and native Windows `msvcrt` locking remain **NOT TESTED / P2**. |
| C3 — integration/compatibility | **GO for private maintainer review within the tested P0/P1 scope** | Native older Git, native Windows, Docker/TTY, network/services, and external plugins remain **NOT TESTED**. |

`GO` means the tested P0/P1 integration may proceed to private maintainer review. It does not mean all deferred findings or every supported environment is certified.

## 8. Related evidence

- [Security fix matrix](security-fix-matrix.md)
- [Compatibility matrix](compatibility-matrix.md)
- [Rollback guide](rollback-guide.md)
- [R1 process-boundary audit](../reports/R1-process-boundary.md)
- [R2 destructive-path audit](../reports/R2-destructive-paths.md)
- [R3 CLI secret/root audit](../reports/R3-cli-secrets-root.md)
- [R4 state-consistency audit](../reports/R4-state-consistency.md)
- [R5 app/dependency audit](../reports/R5-app-dependencies.md)
- [R6 Easy Install asset investigation](../reports/R6-easy-install-assets.md)
