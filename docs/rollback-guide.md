# Security repair rollback guide

## 1. Safety boundary

The repair series closes confirmed P0/P1 defects. Roll it back only for a verified production regression whose impact outweighs reopening those defects, and only after private maintainer/security coordination.

This guide uses additive Git history. **Never use `git reset --hard`**, delete a worktree to simulate rollback, hand-edit published manifests, or deploy an intermediate partially reverted tree. `git revert` preserves provenance and provides a reviewable inverse commit.

Pinned endpoints:

| Role | SHA |
| --- | --- |
| Audited source (`BASE`) | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| Final code target | `f60f9d461ba82d60dc989ada91cee5bfae99d76f` |

The range is linear and contains no merge commit. At `f60f9d4`, an aggregate reverse-patch check over `.github/workflows/ci.yml`, `bench/`, and `easy-install.py` exited 0. That mechanical result does not make runtime rollback safe without the state-recovery step below.

## 2. Preconditions and backups

1. Stop app install, remove, update, sync, Bench init/drop, and Easy Install operations. Establish a single operator for each Bench.
2. Record the deployed commit. The exact commit list and BASE-tree comparison in sections 5 and 6 apply **only** when it equals `f60f9d461ba82d60dc989ada91cee5bfae99d76f`:

   ```sh
   git rev-parse HEAD
   git status --short
   git log --oneline --decorate -20
   ```

   If the deployed commit is a descendant, stop after preserving backups and references. Rebuild and privately review a new revert graph that includes every descendant change; do not copy the exact-target commands or expect their BASE comparison to hold.

3. Start from a clean worktree. If it is not clean, stop and preserve the changes; do not overwrite them.
4. Create recoverable repository references and an offline bundle before editing history:

   ```sh
   git branch archive/security-before-rollback HEAD
   git bundle create ../security-before-rollback.bundle HEAD
   git switch -c rollback/security-p0p1
   ```

5. Take application-consistent backups of every affected Bench, database, `sites` directory, app tree, configuration, and Easy Install deployment metadata. Record checksums and test restoration to an isolated destination. Git does not back up runtime state.
6. Do not place credentials, authenticated URLs, raw child output, or existing `bench.log`/`easy-install.log` contents in the rollback PR or ticket.

## 3. Recover atomic app state before reverting

The current implementation publishes `apps.json` first and `apps.txt` last under one persistent Bench lock. A pending generation in `sites/.apps-state.pending.json` is the recovery authority. Reverting the state code while a pending generation exists can strand a cross-file commit.

For each Bench, use an approved interpreter with the exact `f60f9d4` checkout first on `PYTHONPATH`. Do not rely on an unqualified `python` or an installed `bench` from another environment. Recovery runs before the context yields:

```sh
SECURITY_PYTHON=path/to/approved-python
test "$(git rev-parse HEAD)" = f60f9d461ba82d60dc989ada91cee5bfae99d76f
PYTHONPATH=. "$SECURITY_PYTHON" -c \
  'import bench; print(bench.__file__)'

BENCH_TARGET=path/to/bench PYTHONPATH=. "$SECURITY_PYTHON" - <<'PY'
import os

from bench.utils.state import AppsStateRepository

repository = AppsStateRepository(os.environ["BENCH_TARGET"])
with repository.mutation():
    pass
PY
```

Confirm the printed `bench.__file__` is inside the reviewed checkout before continuing. A failed SHA check, missing interpreter, unexpected import path, or import error is a stop condition.

Then verify, without editing either file:

- `sites/.apps-state.pending.json` is absent;
- `apps.txt` names are unique and in the same order as the keys of `apps.json`;
- `apps.json` parses as an object;
- the app directory and both manifests describe the expected installed set;
- no app-state operation is still running.

If recovery reports corruption, an unknown commit, a token/identity failure, or leaves the pending file, stop and restore into an isolated environment for investigation. **Do not delete the pending file manually.** The two completed manifests remain in the legacy-readable format and need no format conversion.

Persistent `.apps-state.lock` and `.bench-init-<digest>.lock` files may remain after a successful operation; their presence does not prove a lock is held. Older code ignores them. Do not remove them as part of the Git rollback.

## 4. Forward dependency order

The implementation dependency order reconstructed from the Git log is:

```text
I0 foundations → I2 Bench/state → I4 App/Git → C15 unified mutation owner
               → I3 init rollback → I1 CLI → I7 Easy Install
```

The principal commit groups are:

| Owner/group | Commits | Purpose |
| --- | --- | --- |
| I0 foundations | `f9a9d96` through `7d342f0` | Structured process, durable files/locks, safe paths, Git URL parsing, redaction, and typed dependency errors |
| I2 Bench/state | `411a305` through `1d97eb4` | Shell-free Bench Git refs, drop revalidation, state lease, pending generation, and literal commit verification |
| I4 App/Git | `cc20b6c` through `895616d` | App Git/process/path/dependency/cache/state adapters |
| C15 integration | `706c009` | One high-level Bench lease for app mutations |
| I3 init rollback | `2d6ce84` through `7b67b87` | Ownership-aware rollback, nonzero failure, serialization, and target revalidation |
| I1 CLI | `d685c31` | Redacted CLI command logging and failure display |
| I7 Easy Install | `2035ee5` through `092c85b`, then `f60f9d4` | Redacted/discarded child output and fail-fast site creation |
| CI | `20d7902` | Explicit 17-module security suite |
| Compatibility follow-ups | `1ab2126`, `ad02cbc`, `5355170`, `f520a80` | Windows directory-fsync policy, `run_playbook` return, older Git refs, and `HEAD` upstream lookup |

Audit/report commits `96a4965` through `e03ac0d` are evidence, not production dependencies. Retain them unless the security team directs otherwise.

## 5. Required reverse order

Rollback must reverse the dependency chain:

```text
I7 → I1 → I3 → C15 → I4 → I2 → I0
```

Compatibility follow-ups are reverted immediately before the owner group they amend. Remove the CI workflow reference in the same atomic rollback commit that removes its test modules; otherwise CI points at files that no longer exist.

For an exact full code rollback from `f60f9d4`, stage inverse commits without committing or deploying between groups. The lists below are newest-first:

```sh
# I7 Easy Install
git revert --no-commit f60f9d4 092c85b e6afbc3 2035ee5

# I1 CLI
git revert --no-commit d685c31

# I3 init rollback
git revert --no-commit 7b67b87 6b237cd 16b8d41 e6f34a7 2d6ce84

# C15 unified high-level mutation owner
git revert --no-commit 706c009

# I4 App/Git, including its late Git compatibility follow-ups
git revert --no-commit f520a80 5355170
git revert --no-commit \
  895616d 6af92f7 3653762 10df513 ee8f985 0dc0ab7 \
  bec0a3f d917431 5bef07b b4dbe19 93b0af5 0e28a3c \
  e5cbda4 f1d5a9d c7b88c8 58e5618 46fa77d f51a42e cc20b6c

# I2 Bench/state
git revert --no-commit \
  1d97eb4 c98712c 9b23c65 a8fe88e 43fb26d 411a305

# I0 foundations, including its late compatibility follow-ups
git revert --no-commit ad02cbc 1ab2126
git revert --no-commit \
  7d342f0 cfcb988 54c70f3 70d73b7 cdb0be3 7cb6728 \
  2b9ae02 89d9d74 a58ce55 199e338 5a99b1e 8c15e44 \
  1fe6f94 969dbb5 862762c 3970e8d fe3ab47 f9a9d96

# CI must not retain references to removed security test modules
git revert --no-commit 20d7902
```

Do not revert audit reports or this evidence set as part of the production rollback. If any command conflicts, stop. A conflict usually means the starting SHA, dirty-tree assumption, or descendant changes differ from this guide; resolve it through a new reviewed rollback plan, not a guessed merge.

For a narrower rollback, build a separate dependency graph first. Never remove a foundation while retaining a consumer, and never leave the Easy Install or state sequence at an intermediate deployment point.

## 6. Verification before the one rollback commit

No intermediate tree should be deployed. Before committing:

```sh
git diff --cached --check
git diff --check
git status --short
git diff --exit-code \
  6dbfd026e3cb4ccd26725baba08e1a6f48e81588 -- \
  .github/workflows/ci.yml bench easy-install.py
```

The last command must exit 0 for an exact full code rollback. Reports and final evidence documents are intentionally outside that comparison.

Also verify:

- restored backups are readable in an isolated environment;
- no pending app-state generation exists;
- the selected safe legacy smoke tests and completions pass;
- the package can still build in the approved offline environment;
- the rollback diff contains no secret, runtime log, generated cache, artifact, or unrelated edit;
- reviewers explicitly acknowledge which P0/P1 protections the rollback reopens.

Create one reviewable inverse commit only after all checks pass:

```sh
git commit -m "revert: roll back security integration after verified regression"
```

Do not push or deploy until private maintainers approve the commit, restoration test, and monitoring plan. To undo the rollback later, revert this single rollback commit; do not rewrite branch history.

## 7. Easy Install considerations

The safe reverse sequence is `f60f9d4` → `092c85b` → `e6afbc3` → `2035ee5`.

- Reverting only `f60f9d4` retains redaction but restores the old behavior that can continue setup after site creation fails. That intermediate state must not be deployed.
- Reverting the whole I7 group restores raw child-output/exception exposure paths. Existing logs are not cleaned by Git; handle them under the incident-response policy and never attach them publicly.
- `easy-install.py` remains standalone and must not gain a runtime import of `bench` during conflict resolution.
- A repository revert does not change downloaded script copies, image/container/volume state, caches, or deployment `.env` files. Inventory deployed script checksums separately.
- F-18 remains **INSUFFICIENT EVIDENCE**. This series did not change asset generation, the Easy Install workflow, Compose, volumes, caches, or proxy behavior for F-18, so neither the fix nor its rollback may be described as an F-18 asset repair.

## 8. Post-deployment monitoring and restoration

After an approved rollback, keep a single writer for app manifests because the BASE implementation lacks the repaired lock/publication protocol. Monitor site-creation exits, app-manifest parity, init/drop targets, and redacted log handling without recording credentials.

If rollback fails operationally:

1. halt further mutations;
2. preserve logs privately without copying secrets into tickets;
3. restore the verified runtime backup to an isolated destination;
4. revert the single rollback commit after review;
5. repeat the [final verification suite](test-evidence.md) before redeployment.

The [compatibility matrix](compatibility-matrix.md) records platform gaps that must remain labeled **NOT TESTED** throughout rollback review.
