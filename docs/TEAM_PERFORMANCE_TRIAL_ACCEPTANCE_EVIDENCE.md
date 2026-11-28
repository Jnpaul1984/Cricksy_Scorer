# Issue #644 — controlled trial acceptance evidence

**Recommendation: NO-GO for a real pilot.** Synthetic API journeys succeed, but a trial-only user cannot see the retained report in the actual frontend even when the report API returns 200. A missed completion-capture outage also lacks a demonstrated safe reconciliation path. Do not enable any real organization from this evidence. See the [operator runbook](TEAM_PERFORMANCE_TRIAL_OPERATOR_RUNBOOK.md).

## Baseline and isolation

Rehearsal baseline: current main `3ceae61d`, following merges #642 and #643. Policy sources: [approved decisions](ORGANIZATION_TEAM_PERFORMANCE_TRIAL_POLICY_DECISIONS.md), [locked pilot specification](ORGANIZATION_TEAM_PERFORMANCE_PILOT_SPEC.md), [governing checklist](SCHOOL_CLUB_FREE_PERFORMANCE_PRODUCT_CHECKLIST.md). This PR changes only acceptance tests and operational documentation; it does not change approved policy or runtime behavior.

Linux, Python 3.12, existing repository backend dependencies, PostgreSQL 16 in a local disposable Docker container. Separate databases `issue644` (API/browser acceptance) and `issue644reg` (regression resets) were upgraded through Alembic to `20261018030000`. Synthetic adult-labelled accounts use `example.com`; no real organization, grant or production credential is used. Only synthetic availability is enabled through the operator API. Fixed trial clock: activation 2026-11-28 12:00 UTC; premium Games 28–30 November at 17:00 UTC; explicit 14-day boundary. These are test timestamps, not schedules for a live pilot.

The acceptance fixture seeds verified prerequisite/history and frozen player/Team identities. It submits a delivery through `/games/{id}/deliveries`, completes through `/games/{id}/results`, and reads committed results and trial APIs. It does not replace the completion processor or authorization checks. Fault cases inject only completion capture or snapshot serialization failures. Historical ledgers are synthetic recorded evidence, not proof of a real complete match. Browser opt-in serves the real FastAPI app on loopback 8014 and the production Vue bundle on 3000, using a real synthetic bearer token with no API response stubs. The browser's report assertion intentionally fails on the observed runtime defect.

## Coverage and limits

| Approved requirement | Evidence | Limit / conclusion |
|---|---|---|
| T1/T2 exact Team, default-off, 4 insufficient/5 eligible, owner/admin activation | New School and Club API cases: default 403; org-owner enable denied; operator enable 200; four-match activation 409; five-match activation 200; coach activation denied; confirmed America/Barbados timezone | Existing history suite additionally covers 0/5+/timezone/DST/manipulation boundaries. |
| T3/T4 three distinct automatic claims and duplicates | Real delivery and committed result requests; status 1/2/3; repeated result request does not charge; snapshot identities exactly 2–6, 3–7, 4–8 | New route journey complements real two-writer PostgreSQL test in existing trial suite. Result endpoint completion is tested; a full 25-over ball-by-ball natural finish is not rehearsed. |
| T5 correction/refund/review | Existing migrated trial tests verify invalidated third report suppression, operator-only compensating reversal and independent replacement | New fault scenario observes missing capture becomes review_required; no invented recovery. |
| T6 final report and retention | API 200 during exhaustion; immutable snapshot includes Game 3; exact +14-day GET 403 | **Live UI defect blocks report rendering without independent pilot grant.** |
| T7 expiry, review clock and audited extension | Existing PostgreSQL tests include expiry during review, operator-only extension, expiry-gap and repeated-capture exclusion | No real time travel or production deadline extension. |
| T8/T9 no reset and independent grant | Repeat activation and role/tenant regressions; new trial API works while pilot coach-report API is 403 | Enabling a pilot grant to hide the UI defect is not an acceptable workaround. |
| Access/Free boundaries | Viewer 403, foreign user 404; operator revocation 403; committed results survive trial faults; Free Teams and statistics remain accessible | Separate Free browser case checks real Teams after exhaustion. |
| Stale frontend responses | Existing focused Vue tests cover delayed success/failure after Team/context/role/membership changes | Mocked deferred-response tests, distinct from the real API browser reproduction. |

## Runtime findings and separately scoped remediation

**R1 — [#646](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/646): retained report invisible for trial-only staff (live-pilot blocker).** In the actual browser, independent pilot Team listing returns 403, Free Team listing returns 200, exhausted trial status returns 200, and clicking the retained-report button fetches report JSON with HTTP 200. The report table never appears. `OrganizationTeamPerformanceView.vue` still gates the report section with `teamsOrganizationId === organizationId`; the Free-Team fallback does not set that pilot listing marker. Remediation requires a separately reviewed runtime/UI change distinguishing trial report presentation from pilot analytics authority, with a live browser regression for School and Club. Preserve the independent pilot grant and current membership/revocation guards. The opt-in browser assertion remains strict; it is not marked xfail or made to accept missing content.

**R2 — [#647](https://github.com/Jnpaul1984/Cricksy_Scorer/issues/647): missed capture recovery gap (operational blocker).** Injected capture failure leaves Free result HTTP 201 and persisted result HTTP 200, but no completion event. Later staff verification returns `verified: false` and review_required. There is no demonstrated trusted chronology source or supported automatic reconstruction path. Snapshot processing failure differs: a persisted completion event survives and verification atomically retries it once. Remediation should define a separately scoped durable completion/outbox/reconciliation design and operator review procedure against the approved chronology rules. Do not infer order from Game IDs, played dates or result timestamps, create ad-hoc consumption rows, or claim an extension supplies missing evidence.

**Known unrelated frontend failure.** `coachProPlusVideoSessionsModalRendering.spec.ts`, case “falls back to quick_results when deep_results is null,” expects “Quick analysis complete” but receives the in-progress message. This was recorded during #643; no video/AI code or tests are changed here. Focused Team Performance results must be distinguished from that failure.

## Reproduction commands

Run only against disposable databases. The shared fixture truncates test data. Use a task-specific nonproduction `APP_SECRET_KEY` and the local test database URL; never substitute production credentials.

```bash
export APP_SECRET_KEY=issue644-synthetic-only
export DATABASE_URL=postgresql+asyncpg://test:test@localhost:5433/issue644
export PHASE7B_POSTGRES_MIGRATED_TESTS=1
python -m alembic -c backend/alembic.ini upgrade head
pytest backend/tests/test_organization_performance_trial_acceptance.py -q --tb=short
# Build the real browser fixture against its loopback API first:
VITE_API_BASE=http://127.0.0.1:8014 npm --prefix frontend run build-only
# Run each live case in a separate process (isolates server/client event loops):
ISSUE644_BROWSER=1 pytest backend/tests/test_organization_performance_trial_acceptance.py -q -k 'none and school' -x --tb=short
ISSUE644_BROWSER=1 pytest backend/tests/test_organization_performance_trial_acceptance.py -q -k 'none and club' -x --tb=short
```

The opt-in runner requires Docker, `cypress/included:15.8.1`, installed frontend dependencies, available loopback ports 8014/3000 and the checkout under `/workspace` (mounted into the browser container). It writes synthetic browser logs into a unique private temporary directory printed by the fixture. Earlier reproduction logs were captured locally as `/tmp/issue644-browser-{school,club}.log`. Do not upload raw logs without checking for authentication material. Ordinary CI runs the API cases in the existing `test_organization_*.py` PostgreSQL gate; it skips live-browser fixture mode unless explicitly enabled. Ordinary School Free Cypress retains its intercepted tests and skips the live-only cases. An opt-in skip is not a passing live journey.

Regression command, on the separate migrated `issue644reg` database:

```bash
pytest backend/tests/test_organization_team_performance_trial.py \
  backend/tests/test_organization_team_performance.py \
  backend/tests/test_team_performance_history.py \
  backend/tests/test_team_performance_phases.py \
  backend/tests/test_team_coach_report.py backend/tests/test_school_match_setup.py -q --tb=short
npm --prefix frontend run type-check
npm --prefix frontend run test:unit -- OrganizationTeamPerformanceView.spec.ts coachProPlusVideoSessionsModalRendering.spec.ts
ruff check backend/tests/test_organization_performance_trial_acceptance.py
ruff format --check backend/tests/test_organization_performance_trial_acceptance.py
git diff --check
```

## Recorded results

- Initial API rehearsal: 6/6 passed, School/Club × normal/snapshot-fault/capture-fault. The final fixture also checks a later Free result and statistics request after revocation.
- Real browser: School 1 passed (Free Teams), 1 failed (retained report), 14 intercepted cases pending; Club the same. Totals: **2 passed, 2 failed, 28 pending**. Both report requests returned HTTP 200. These failures determine NO-GO and remain reproducible, without xfail or weakened assertions.
- Focused Team Performance Vue tests: **28/28 passed**. Combined with the known Coach Pro Plus file: **43 passed, 1 failed** (44 total). The unrelated failure is recorded above.
- Frontend typecheck and production build passed. Local configured pre-commit hooks all passed (Ruff, format, mypy, end-of-file, whitespace, private-key detection; YAML not applicable). `git diff --check` passed.
- Broader migrated PostgreSQL regressions and required repository CI are reported with their final results in the linked PR; optional live-browser mode is explicitly excluded from green ordinary CI.

## Decision boundary

A passing repository CI run verifies the ordinary gates; it cannot override R1's failing opt-in live journey or establish production readiness. Before GO, close R1 and R2 with separately approved fixes and rehearse their actual API/UI/scoring behavior, natural match completion, monitoring/support and immutable audit rollback. Obtain separate owner approval for named real Teams and a bounded pilot. This PR neither merges nor deploys any application and creates no production activation.
