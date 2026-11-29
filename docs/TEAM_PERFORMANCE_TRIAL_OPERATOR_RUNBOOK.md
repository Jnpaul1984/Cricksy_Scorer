# Team Performance controlled-pilot operator runbook

This runbook accompanies Issue #644 and the approved [trial decisions](ORGANIZATION_TEAM_PERFORMANCE_TRIAL_POLICY_DECISIONS.md). It does not authorize a live pilot. School and Club use the same controls. The final rehearsal uses main `c5e4933f`, after merged #645, #648 and #649, and migration head `20261018040000`. Use synthetic adults and disposable PostgreSQL for rehearsal. Production activation requires separate owner authorization and closure of the blockers in the [acceptance evidence](TEAM_PERFORMANCE_TRIAL_ACCEPTANCE_EVIDENCE.md).

## Prerequisites and scope

Record the reviewed application commit, migration head, organization and exact active Team, authorized organization owner/admin, confirmed IANA venue timezone, planned monitoring period and named platform operator. Confirm that the active operator has the existing platform `is_superuser` authority; organization admin is insufficient. Use an authenticated session, never place tokens in tickets, shell history or shared evidence. Confirm five distinct verified prior official original 25-over matches, with trusted dates, frozen saved-Team attribution and valid batting/bowling delivery evidence. Four matches are insufficient. Shortened original-25 matches can qualify; original-50 reduced to 25 cannot. The scoring workflow has no played-date confirmation UI: authorized staff must use the existing Game metadata API with its current revision and an attestation reason. A fixture date or a completed score alone is insufficient.

Do not edit trial tables, copy historical completion timestamps, reset a Team trial, seed pilot grants, or derive chronology from IDs. The five prerequisites are audit identities; reports roll to the latest five verified matches including each consumed premium Game. Existing Free features and the independent Performance pilot grant are separate.

## Controlled commands

All paths below are private authenticated APIs. Send JSON through the existing API client with the stated contextual identity. Record response status and audit identifiers in restricted operational evidence; do not publish Game/player/token data.

| Action | Method and path | JSON / authority |
|---|---|---|
| Enable or revoke availability | `PUT /api/organizations/{org}/team-performance/trial-availability` | `enabled`, nonempty `reason`; platform operator only |
| Activate eligible Team | `POST /api/organizations/{org}/team-performance/teams/{team}/trial/activate` | `venue_timezone`, `reason`; active contextual owner/admin |
| Check status | `GET .../trial` | current owner/admin/coach; used/remaining games, state and deadlines only |
| View saved report | `GET .../trial/report` | current authorized staff; evidence revalidated |
| Retry verification | `POST .../trial/verify?game_id={game}` | contextual owner/admin; retries existing trusted completion evidence; cannot create credits |
| Request review | `POST .../trial/review?game_id={game}` | `reason`; contextual owner/admin |
| Resolve or compensate invalid charge | `POST .../trial/resolve` | `reason`, optional `reverse_game_id`; platform operator only |
| Extend for verified system fault | `POST .../trial/extend` | timezone-aware `new_expires_at`, `reason`; platform operator only |
| Revoke exact Team trial | `POST .../trial/revoke` | `reason`; platform operator only |

The server determines activation UTC timestamp and local date using the confirmed timezone. It never accepts arbitrary activation dates. Do not promise a replacement credit until the platform operator verifies invalid consumption and appends a compensating event. The offer remains limited to three valid consumed Games. The 90-day clock continues during review; an extension requires a verified fault, explicit reason and audit. Completion after an extension uses immutable server-side evidence and the deadline in force when it occurred; events from an expired gap remain excluded. An extension cannot create or reconstruct missing completion evidence. Do not override this through metadata changes.

## Monitor and reconcile

Before and after every qualifying match, compare status with restricted read-only database evidence: `game_completion_evidence`, `game_completion_dispatch`, `game_completion_recovery_audit`, `team_performance_trials`, `team_performance_trial_completions`, `team_performance_trial_consumptions`, `team_performance_trial_events`, and `team_performance_trial_snapshots`. Check exact trial/organization/Team scope, unique Game claim, three-valid-game limit, prerequisite fingerprints, snapshot source identities/revisions/digests and reported deadlines. Audit changes belong in append-only events. A GET must never consume a Game.

Issue #647 uses the owner-approved atomic Game + minimal-evidence boundary described in [completion recovery](TEAM_PERFORMANCE_COMPLETION_RECOVERY.md). If minimal evidence cannot persist, completion rolls back: inspect the persisted Game/ledger and retry completion after repairing the persistence fault. Do not resubmit a delivery that already committed in an earlier scoring write. Do not tell staff it completed. After Game and evidence commit, later trial failures preserve the Free result.

1. Authenticate as an active platform operator and GET `/api/admin/team-performance/completion-recovery`. Inspect `pending`, `failed`, `review_required`, `processed` counts and `oldest_pending_at`. Nonzero failures, review cases or aging pending work require triage. No Game/player identifiers or raw errors are returned.
2. Confirm the Game/result commit and immutable core proof using restricted read-only database evidence. Watch `Trial completion dispatch failed` and `Trial completion recovery deferred; durable evidence retained` in application logs. A deferred dispatcher may leave a pending item without an attempt record; the oldest-pending timestamp detects that case.
3. After repairing the fault or restarting the process, POST `/api/admin/team-performance/completion-recovery/reconcile` with an explicit incident reason and a limit of 1–100. Staff owners/admins cannot invoke this global operation. Each item commits independently; a batch failure does not imply rollback of earlier successful items.
4. Recheck counts and read-only evidence: one core proof, at most one trial claim for each Game, original timestamps/fingerprints retained, correct rolling snapshot. Repeat a bounded batch if work remains. Work with fewer attempts is prioritized so blocked items do not monopolize successive bounded batches; claims still follow original verified completion order. `processed` includes ineligible/unchargeable work; verify actual claim counts independently. Repeated recovery must not add credits or charges.
5. For `review_required`, inspect source revision/fingerprint and scope; use the existing approved operator trial-review controls. Do not clear review by editing queue/ledger tables. Clock ties, changed evidence and legacy missing proof cannot supply trusted order. A Team or organization that was inactive at occurrence does not become eligible retroactively when reactivated. Retain unresolved cases and escalate when the existing approved controls cannot resolve them safely.

For a legacy completion with no durable proof, staff verification still returns false and requests review. Do not reconstruct order from a result, played date, Game ID or metadata confirmation timestamp. An audited expiry extension supplies neither missing proof nor permission to consume a Game from an expired gap. A retained report's 14-day window stays anchored at the original third completion, including when reconciliation is delayed. Monitor and reconcile before that window elapses; do not promise an automatic reset or extension.

The runtime performs immediate post-commit dispatch and offers bounded operator reconciliation, not a periodic scheduler or alert-delivery service. Restarting the API alone does not drain a failed backlog: the synthetic School and Club API rehearsals explicitly verify zero consumption after restart, then one consumption after the authorized reconciliation request. A healthy health endpoint does not establish trial-processing health.

Before a live pilot, require an assigned operator and backup, an agreed response window, and tested monitoring that detects both failed work and aging pending work, including after a process outage. Alert delivery, acknowledgement, credentials, handover and recovery ownership must be rehearsed in the intended environment; none is established by local API polling. A count of `processed` is not a count of valid consumed Games. Do not expose the global monitoring API or platform token to organization staff or a browser dashboard.

For an unattended pilot, a controlled periodic reconciler and operational alerts are required. Invoke only the existing bounded operator API using an approved platform identity, retain the incident/batch reason and audit, avoid overlapping invocations where possible, and recheck the backlog and failures after each batch. PostgreSQL locking makes concurrent retries safe, but automation must not endlessly retry review cases, erase failures, change timestamps or extend a trial. Scheduling and alerts are infrastructure work outside this acceptance PR. An explicitly attended pilot could instead use recorded manual polling and reconciliation before/after every match and restart, with continuous support coverage accepted by the owner. No such staffing acceptance, delivery configuration or alert channel has been verified here. Do not treat a manual rehearsal as deployed automation.

For corrections or undo, withhold invalidated verified reports, preserve all history, and route the dispute to the platform operator. Check remaining prerequisite and consumption fingerprints before resolution. Preserve independent pilot access controls. A replacement qualifying Game must supply its own trusted completion event and evidence.

## Exhaustion, retention and Free checks

After Game 3, confirm exhaustion, zero remaining, immutable rolling snapshot containing premium Game 3 and the 14-day server-time access deadline. During retention, recheck current user, membership, contextual role, active organization/Team and revocation. Corrected evidence must fail closed. No new calculation, export or public sharing is permitted during retained access. At the deadline, retained GET must deny access. Confirm ordinary Teams, scoring, results and Free statistics remain usable after exhaustion, expiry and revocation.

## Stop and rollback

On overconsumption, tenant disclosure, unverified evidence, missing final report, interrupted Free scoring, unaudited policy change or unresolved capture failure, stop the rehearsal/pilot and record NO-GO. Revoke availability with a reason; confirm private trial requests deny access. Preserve independent pilot grants and Free entitlement state. Export only restricted internal audit evidence through approved database administration; no product export is introduced here.

Application rollback must preserve the additive trial schema and all audit/consumption/snapshot history. Reverting application changes is distinct from database downgrade. The migration refuses downgrade when availability or history exists; never bypass that guard. After rollback, verify Free scoring, result retrieval and tenant isolation, then retain the incident record. Dispose only the explicitly named synthetic test databases after evidence capture.

For recovery-version rollback, first stop reconciliation callers and revoke synthetic/authorized pilot availability through the current operator API. Preserve a restricted backup and record the current migration revision, immutable proof IDs/timestamps/digests, consumption identities and report-source fingerprints. Keep the current migration tooling available: an older checkout does not know the additive recovery revision. Do not run its migration tool against this schema. The final API rehearsal runs the real populated downgrade and checks that it refuses with all inspected evidence unchanged.

An application rollback to pre-recovery `9c05d220` retains the additive tables but stops generating new core completion proof. Keep trials unavailable throughout that interval and inspect Free scoring/results using the rolled-back application. Do not subsequently infer missing order from matches completed in that interval. Restore the recovery-capable version, recheck evidence integrity and monitoring, reconcile only genuine durable work, and retain legacy/missing-proof cases for review. Application compatibility in a disposable loopback process is distinct from a production release, backup restoration or infrastructure failover.

## Future GO criteria

Require all approved T1–T9 evidence, real API/browser/scoring parity, concurrency, expiry/revocation/correction tests, confirmed final report and retention denial, monitored failure recovery and reconciled missing-event handling, green required CI on the reviewed commit, named support coverage, and separate owner approval. Unit or intercepted browser success does not prove production configuration, delivery completeness, commercial readiness or operational alerting.
