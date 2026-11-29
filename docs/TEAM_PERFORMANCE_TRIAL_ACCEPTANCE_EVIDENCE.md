# Issue #644 — controlled trial acceptance evidence

**Synthetic School/Club acceptance passed. Real-pilot recommendation remains NO-GO pending operational readiness and separate owner authorization.** Both complete live-browser journeys now pass, including the strict Team-selection assertion. No production runtime defect was demonstrated in the two remaining blockers. This investigation corrects acceptance-harness defects and preserves the existing fail-closed policy. See the [operator runbook](TEAM_PERFORMANCE_TRIAL_OPERATOR_RUNBOOK.md).

## Baseline and preserved evidence

Application baseline: main `9cb76deb`, after merged #652, #649 and #648. Migration head: `20261018040000`. Draft PR #650 retains its original acceptance work and the historical failure evidence at `5f3fb332`; that revision was preserved before incorporating current main. The completed staged journeys used test commit `19ddc1bc`. Only the declared six acceptance-test/document files changed; no runtime, permission, billing, scoring, CI or migration implementation changed.

The recovered original logs, later failing runs, private structured diagnostics and restricted disposable-database dumps were retained locally. The original worktree and its pre-existing edit were preserved. Raw browser logs can contain synthetic authentication material; review them before sharing.

Validation used PostgreSQL 16 in a disposable local Docker container, separately migrated `issue644` (School), `issue644club` (Club) and `issue644reg` (regressions), synthetic adult-labelled `example.com` identities, real FastAPI on loopback 8014/8015 and production Vue bundles on 3014/3015. Cypress used `cypress/included:15.8.1`. The application rollback checkout was pre-recovery `9c05d220`. Clock injection and played dates are synthetic test data, not a real pilot schedule. No real organization or trial was activated.

## School Game 2: correct review, invalid fixture state

The recovered browser/API log shows Game 2 creation followed by a metadata PATCH to the already-consumed Game 1. The helper repeatedly registered the same `created` alias. Cypress could return an earlier matching response, so the helper used Game 1's ID while the browser had navigated to a new Game. A focused real-browser reproduction failed on the third create operation because the returned Game ID was already in the test's list.

Changing consumed Game 1's confirmed date/revision invalidates its saved source fingerprint. The service correctly enters `review_required` with **“Previously verified Game evidence changed”** before report serialization. Consequently `counts.failed` is zero: the injected serializer outage was not the branch reached by that corrupted fixture. This is correct policy enforcement, not a dispatch-classification runtime defect.

The correction binds each create wait to a unique operation and checks the actual scoring route before any metadata PATCH. Four migrated-PostgreSQL classification cases cover School and Club independently:

- With unchanged consumed evidence, a snapshot serializer fault produces `failed`; removing the fault and authorized reconciliation creates exactly the second claim and snapshot.
- With consumed-source metadata changed, the dispatch is `review_required`, the original claim history is preserved, no second claim is added, and report access is denied even after reconciliation. The exact review reason is asserted.

The main browser journey still strictly requires a failed retryable dispatch for its clean snapshot-fault scenario. It does not accept `review_required` as a passing substitute. No chronology, fingerprint, role or operator guard was relaxed.

## Club Game 2: incomplete asynchronous operation, premature harness waits

An over-start HTTP 200 acknowledges the POST. The actual scorer then fetches and applies a fresh snapshot, updates the bowler, re-enables scoring and closes its modal. Submit is intentionally disabled while that operation is pending. The old helper repeatedly registered an over-start alias and proceeded after the POST, without waiting for the completed UI operation.

A real-browser diagnostic delayed only the actual snapshot response body by four seconds. In both School and Club, across two consecutive Games, Submit remained disabled after the successful POST, then became enabled after the real snapshot completed; the next delivery succeeded. No response body or authorization result was fabricated.

Investigation reruns also exposed the default five-second request wait as too short for the automatic opening-over POST after innings setup. API logs measured **6.70 seconds (School)** and **10.64 seconds (Club)** between the successful innings-start and opening-over responses. The server had started the over correctly while Cypress reported a missing request. An earlier investigation failure had the same 6.86-second pattern. These were harness timing failures, not evidence of a missing server operation.

The corrected harness registers innings/over observers once before navigation, consumes their responses in sequence, uses explicit 60-second bounds for asynchronous innings/over requests, and waits for the actual modal to close. Submit must still become enabled normally; there is no forced click or altered scorer state. The ordered prerequisite, premium-Game and retention/rollback cases preserve every original assertion and verify the exact prior trial/claim state before proceeding. Separating the cases also releases completed Cypress command history between stages.

Both corrected full journeys passed Game 2 beyond the original Club stop, reconciled the snapshot fault to exactly two claims, and displayed the rolling report. No permanent disabled-control runtime defect was reproduced. No production fix or separate runtime PR was necessary.

## Recorded results

| Validation | Actual result |
|---|---|
| Migrated PostgreSQL final API and recovery/history regressions | **90 passed, 2 live-browser cases deselected, 8 warnings**, 1668.35 seconds. Includes six final API cases: the two original natural-completion/restart/rollback cases and all four new dispatch-classification cases. |
| School complete live journey | Outer pytest **1 passed, 7 deselected, 5 warnings**, 2544.76 seconds. Cypress **6 passed, 2 diagnostic-only pending**. All five ordered acceptance stages and the unchanged strict selector case passed. |
| Club complete live journey | Outer pytest **1 passed, 7 deselected, 5 warnings**, 2540.89 seconds. Cypress **6 passed, 2 diagnostic-only pending**. All five ordered acceptance stages and the unchanged strict selector case passed. |
| Focused real-browser diagnostics | **3 passed per organization**: three distinct created Game identities, delayed real-snapshot Submit behavior across consecutive Games, and strict Team selection. The long acceptance case was intentionally excluded from that earlier diagnostic run. |
| Focused Team Performance Vue units | **48 passed**. Covers selection, private-report presentation, role/membership/context changes and stale responses. |
| Tooling | Frontend typecheck, School/Club production builds, standalone Cypress TypeScript, scoped ESLint, Ruff check/format and diff check passed. |
| Required CI | All **17 checks passed on `19ddc1bc`**, including full School Free PostgreSQL, deploy-validation parity, School Free E2E, lint and build/typecheck. Subsequent documentation-only commit checks are recorded with their final status in PR #650. Ordinary CI excludes opt-in live mode and is not a replacement for its results. |

Each complete browser journey scores a full 300-legal-ball prerequisite match and three original-25 premium Games through actual controls, without manually posting a result. It verifies four-match activation denial, five-match admin activation, unauthorized-role denials, capture failure/restart/reconciliation, snapshot failure/reconciliation, rolling report sources, duplicate prevention, exhaustion, report access during retention, exact 14-day denial, viewer/foreign/pilot denials, revocation, Free scoring/statistics/Teams and application rollback with availability off. The populated schema downgrade refuses and preserves inspected evidence.

Final restricted diagnostics for **each** organization show eight immutable completion proofs, eight processed dispatches, no review entries, zero pilot grants, three claims, three snapshots and exhausted trial state. The final snapshot's sources and hash survive rollback and restart. The dedicated negative classification tests separately preserve `review_required` for genuinely changed evidence; zero reviews in the clean journey is not permission to suppress real review cases.

The strict Team-selection case is unchanged from the preserved #650 baseline apart from whitespace. #651 is fixed by already-merged #652; no pilot grant or authorization marker is fabricated here. Historical unrelated Coach Pro Plus unit failure reports are not presented as a new pass or failure in this investigation; only the focused 48-unit result was rerun locally.

## Reproduction and evidence scope

Use disposable local databases only. The fixture truncates test data. Install backend/frontend dependencies, migrate each database to head, and provide an isolated pre-recovery checkout at `ISSUE644_ROLLBACK_ROOT`. Build School first, then Club so the School build does not remove the Club subdirectory.

```bash
export APP_SECRET_KEY=issue644-synthetic-only
export PHASE7B_POSTGRES_MIGRATED_TESTS=1
export ISSUE644_ROLLBACK_ROOT=/workspace/issue644pre
export DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644reg
python -m alembic -c backend/alembic.ini upgrade head
pytest backend/tests/test_organization_performance_trial_final_acceptance.py \
  backend/tests/test_organization_team_performance_completion_recovery.py \
  backend/tests/test_organization_performance_trial_acceptance.py \
  backend/tests/test_team_performance_history.py -o addopts='' -q -k 'not full_live'

VITE_API_BASE=http://127.0.0.1:8014 npm --prefix frontend run build-only
VITE_API_BASE=http://127.0.0.1:8015 npm --prefix frontend run build-only -- --outDir dist/club
# Use separately migrated databases; run each organization in its own process.
DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644 \
  ISSUE644_FINAL_BROWSER=1 ISSUE644_FINAL_API_PORT=8014 \
  pytest backend/tests/test_organization_performance_trial_final_acceptance.py -o addopts='' -q -k 'full_live and school'
DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644club \
  ISSUE644_FINAL_BROWSER=1 ISSUE644_FINAL_API_PORT=8015 \
  pytest backend/tests/test_organization_performance_trial_final_acceptance.py -o addopts='' -q -k 'full_live and club'
```

The opt-in runner needs Docker, the Cypress image, installed dependencies, and free API/UI/control ports 8014/3014/8016 (School) or 8015/3015/8017 (Club). Add `ISSUE644_BROWSER_DIAGNOSTICS=1` for the focused diagnostic mode instead of the ordered full journey. It retains real server responses and private evidence. An excluded diagnostic or opt-in case is not counted as a passing acceptance case.

## Remaining GO boundary

The two investigated browser blockers are resolved in the acceptance harness; existing policy review and all security checks remain intact. No environment blocker remains for this disposable local rehearsal. Keep PR #650 draft and do not infer permission to activate real Teams.

A real pilot remains **NO-GO** until monitoring and alert delivery in the intended environment, reconciliation ownership, response windows, named operator/backup and staff handover are rehearsed and accepted, required CI on the reviewed commit is green, and the owner separately authorizes named Teams and a bounded pilot. Local polling, synthetic rollback and green CI do not establish deployed alerting, backup restoration or production failover. This PR neither merges nor deploys software and authorizes no real trial or billing change.
