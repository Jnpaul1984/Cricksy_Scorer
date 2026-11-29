# Issue #644 — controlled trial acceptance evidence

**Recommendation: NO-GO for a real pilot.** The migrated PostgreSQL API rehearsals pass, but neither final School nor Club live-browser journey passes. Both strict Team-selection cases fail as tracked in [#651](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/651). Do not enable a real organization or infer that uncompleted browser steps passed. See the [operator runbook](TEAM_PERFORMANCE_TRIAL_OPERATOR_RUNBOOK.md).

## Baseline and isolation

The final rehearsal uses main `c5e4933f` after merged #645, #648 and #649, on draft PR #650's existing branch `codex/issue-644-final-acceptance` (recovered from commit `a0802c87a04fd12de322debbce495da30f637c87`). Migration head is `20261018040000`. The recovered branch was checked out in an isolated worktree; the original checkout and its pre-existing working-tree edit were preserved. This PR changes acceptance tests and operational documents only. Policy and runtime behavior are unchanged.

Validation used Linux, PostgreSQL 16 in a disposable local Docker container, separate `issue644` (School) and `issue644club` (Club) databases, synthetic adult-labelled `example.com` identities, loopback FastAPI ports 8014/8015, production Vue bundles on 3014/3015, and `cypress/included:15.8.1`. The browser uses real synthetic bearer tokens and no API response stubs. A detached pre-recovery checkout at `9c05d220` supplies the rollback guard. No real Team, production credential, deployment or live trial was used. Synthetic clock values and played dates are test data, not a pilot schedule.

The fixture begins with four verified historical matches, scores a full original-25-over prerequisite match through the actual delivery controls, checks four-match activation denial and five-match admin activation, then attempts three premium matches. Faults target completion capture in Game 1 and snapshot processing in Game 2. The API suite separately checks natural completion, restart/reconciliation, evidence, and populated downgrade refusal for School and Club.

## Recorded validation

| Check | Result and scope |
|---|---|
| Migrated PostgreSQL final API cases | **2 passed, 2 browser cases deselected**, 5 existing warnings. School and Club natural result, capture-fault restart, authorized reconciliation, unique claim/snapshot, Free result preservation and populated downgrade refusal passed. |
| Focused migrated PostgreSQL regressions | **84 passed** across completion recovery, trial acceptance and Team Performance history. |
| Focused Vue unit tests | **41 passed** for `OrganizationTeamPerformanceView.spec.ts`. |
| Frontend/tooling | Frontend typecheck, production build, standalone Cypress TypeScript check, Ruff check/format and `git diff --check` passed. |
| Existing PR CI at `a0802c87` | All required checks passed, including the full School Free PostgreSQL gate and deploy-validation parity. Any later commit needs its own CI result; green ordinary CI excludes the opt-in live browser cases. |
| School final opt-in live browser | **0 passing, 2 failing**. The long case scored the full 300-ball prerequisite match, activated, completed Game 1, restarted/reconciled its capture fault to one claim and visible retained report, and completed Game 2. It stopped before Game 2 reconciliation because the monitor assertion expected `counts.failed > 0` but received 0; restricted PostgreSQL inspection found one `review_required` dispatch and only one claim. The strict Team selector case failed: `select[aria-label="Team"]` was absent. Game 3, exhaustion, retention deadline, Free scoring after revocation and application rollback were **not reached** in this browser run. |
| Club final opt-in live browser | **0 passing, 2 failing**. The long case scored the full prerequisite match, activated, completed Game 1, restarted/reconciled its capture fault to one claim and visible retained report. During Game 2, after a successful next-over API response, the real scorer kept `submit-delivery` disabled until Cypress timed out. PostgreSQL showed that Game in progress with the new over started. The strict Team selector case again failed because `select[aria-label="Team"]` was absent. Game 2 completion/reconciliation, Game 3, exhaustion, retention deadline, Free scoring after revocation and application rollback were **not reached** in this browser run. |

Earlier live attempts exposed harness timing races around next-over, innings and result presentation. The final harness waits for the visible next-over and innings controls, a stable completed-game snapshot, and the result on the viewer page. It no longer requires the transient `needs_new_innings` flag after the visible innings gate. These changes do not relax the Team-selection assertion or accept a missing claim/report. The final outcomes above are from the corrected harness. Raw local Cypress/API logs are private test artifacts and may contain synthetic authentication material; do not upload them without review.

## Acceptance implications

Merged [#646](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/646) / #648 addressed the earlier trial-only retained-report presentation failure. In the final runs, School and Club both displayed the first retained report without an independent pilot grant. Merged [#647](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/647) / #649 added the durable completion boundary and operator reconciliation. The migrated API tests and first live premium claim in each organization confirm restart recovery with one claim. The School Game 2 live monitor result was `review_required`, not the browser test's expected `failed`; no later recovery is claimed from that run. Investigate the exact dispatch state and source evidence before any pilot.

The live Team-selection failure remains [#651](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/651): trial-only staff with no independent pilot grant cannot choose the exact Team through the expected selector. The assertion remains enabled and strict for School and Club. Do not seed a pilot grant to make this pass; the grant is an independent entitlement.

The Club disabled scoring control after an acknowledged over start requires investigation against the real scorer and snapshot state. No application or policy fix is included in this acceptance PR. The latest browser runs do not establish three valid consumptions, final rolling report, 14-day denial, Free scoring after revocation, or application rollback parity. The passing API/rollback tests establish those paths only at their stated API scope.

An unrelated Coach Pro Plus unit case previously reported by this PR remains outside the Team Performance scope: the combined focused run had **56 passed, 1 known unrelated failure** (`coachProPlusVideoSessionsModalRendering.spec.ts`, quick-results fallback). The Team Performance-focused 41-unit pass above is the relevant local unit result.

## Reproduction

Use only disposable local databases and a task-specific synthetic secret. The fixture truncates test data; never point it at production. Upgrade each database to `20261018040000` first. Build each production Vue bundle against its matching loopback API; `dist/club` is the Club output directory. Provide an isolated pre-recovery checkout for the populated rollback guard.

```bash
export APP_SECRET_KEY=issue644-synthetic-only
export PHASE7B_POSTGRES_MIGRATED_TESTS=1
export ISSUE644_ROLLBACK_ROOT=/workspace/issue644pre
export DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644
python -m alembic -c backend/alembic.ini upgrade head
pytest backend/tests/test_organization_performance_trial_final_acceptance.py -q -k 'not full_live' --tb=short
VITE_API_BASE=http://127.0.0.1:8014 npm --prefix frontend run build-only
ISSUE644_FINAL_BROWSER=1 ISSUE644_FINAL_API_PORT=8014 pytest backend/tests/test_organization_performance_trial_final_acceptance.py -q -k 'full_live and school' --tb=short

# For Club, use a separate migrated issue644club database and a production
# bundle in frontend/dist/club built with VITE_API_BASE=http://127.0.0.1:8015.
DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644club \
  ISSUE644_FINAL_BROWSER=1 ISSUE644_FINAL_API_PORT=8015 \
  pytest backend/tests/test_organization_performance_trial_final_acceptance.py -q -k 'full_live and club' --tb=short
```

The opt-in runner requires Docker, installed frontend dependencies, `cypress/included:15.8.1`, and free loopback ports 8014/3014/8016 (School) or 8015/3015/8017 (Club). It writes private browser logs to unique temporary directories. Ordinary CI deselects these cases; a skipped opt-in case is not a passing browser journey.

## Decision boundary

Keep PR #650 in draft and the real pilot at **NO-GO**. Resolve and rerun #651 and the observed live browser blockers, then demonstrate all later UI/scoring, retention and rollback assertions. Require green CI on the reviewed commit, monitored recovery and support arrangements in the intended environment, and separate owner approval for named real Teams before any activation. This evidence does not authorize merging, deployment, billing or a real trial.
