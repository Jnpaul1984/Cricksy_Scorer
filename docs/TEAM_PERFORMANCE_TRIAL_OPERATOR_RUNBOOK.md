# Team Performance controlled-pilot operator runbook

This runbook accompanies Issue #644 and the approved [trial decisions](ORGANIZATION_TEAM_PERFORMANCE_TRIAL_POLICY_DECISIONS.md). It does not authorize a live pilot. School and Club use the same controls. Use synthetic adults and disposable PostgreSQL for rehearsal. Production activation requires separate owner authorization and closure of the blockers in the [acceptance evidence](TEAM_PERFORMANCE_TRIAL_ACCEPTANCE_EVIDENCE.md).

## Prerequisites and scope

Record the reviewed application commit, migration head, organization and exact active Team, authorized organization owner/admin, confirmed IANA venue timezone, planned monitoring period and named platform operator. Confirm that the active operator has the existing platform `is_superuser` authority; organization admin is insufficient. Use an authenticated session, never place tokens in tickets, shell history or shared evidence. Confirm five distinct verified prior official original 25-over matches, with trusted dates, frozen saved-Team attribution and valid batting/bowling delivery evidence. Four matches are insufficient. Shortened original-25 matches can qualify; original-50 reduced to 25 cannot.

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

The server determines activation UTC timestamp and local date using the confirmed timezone. It never accepts arbitrary activation dates. Do not promise a replacement credit until the platform operator verifies invalid consumption and appends a compensating event. The offer remains limited to three valid consumed Games. The 90-day clock continues during review; an extension requires a verified fault, explicit reason and audit. New capture after an extension conservatively excludes Games on or before its venue-local date unless a preexisting completion event supplies order. Do not override this through metadata changes.

## Monitor and reconcile

Before and after every qualifying match, compare status with restricted read-only database evidence: `team_performance_trials`, `team_performance_trial_completions`, `team_performance_trial_consumptions`, `team_performance_trial_events`, and `team_performance_trial_snapshots`. Check exact trial/organization/Team scope, unique Game claim, three-valid-game limit, prerequisite fingerprints, snapshot source identities/revisions/digests and reported deadlines. Audit changes belong in append-only events. A GET must never consume a Game.

Watch application exceptions `Trial completion capture failed for Game` and `Trial completion processing failed for Game`. Confirm Free completion/result was committed independently. No periodic reconciliation worker or operator alert delivery was demonstrated by this rehearsal; a human must inspect these failures until separately implemented and validated.

For processing/snapshot failure with a persisted completion event, owner/admin may request verification. Confirm the transaction creates one claim and one report and repeated requests do not charge again. For capture failure with no event, verification returns false and requests review. Do not reconstruct trusted order from a result, played date, Game ID or metadata confirmation time. Escalate the missing-event case; the current controls do not demonstrate a safe automatic recovery path. An audited expiry extension alone does not supply missing completion evidence.

For corrections or undo, withhold invalidated verified reports, preserve all history, and route the dispute to the platform operator. Check remaining prerequisite and consumption fingerprints before resolution. Preserve independent pilot access controls. A replacement qualifying Game must supply its own trusted completion event and evidence.

## Exhaustion, retention and Free checks

After Game 3, confirm exhaustion, zero remaining, immutable rolling snapshot containing premium Game 3 and the 14-day server-time access deadline. During retention, recheck current user, membership, contextual role, active organization/Team and revocation. Corrected evidence must fail closed. No new calculation, export or public sharing is permitted during retained access. At the deadline, retained GET must deny access. Confirm ordinary Teams, scoring, results and Free statistics remain usable after exhaustion, expiry and revocation.

## Stop and rollback

On overconsumption, tenant disclosure, unverified evidence, missing final report, interrupted Free scoring, unaudited policy change or unresolved capture failure, stop the rehearsal/pilot and record NO-GO. Revoke availability with a reason; confirm private trial requests deny access. Preserve independent pilot grants and Free entitlement state. Export only restricted internal audit evidence through approved database administration; no product export is introduced here.

Application rollback must preserve the additive trial schema and all audit/consumption/snapshot history. Reverting application changes is distinct from database downgrade. The migration refuses downgrade when availability or history exists; never bypass that guard. After rollback, verify Free scoring, result retrieval and tenant isolation, then retain the incident record. Dispose only the explicitly named synthetic test databases after evidence capture.

## Future GO criteria

Require all approved T1–T9 evidence, real API/browser/scoring parity, concurrency, expiry/revocation/correction tests, confirmed final report and retention denial, monitored failure recovery and reconciled missing-event handling, green required CI on the reviewed commit, named support coverage, and separate owner approval. Unit or intercepted browser success does not prove production configuration, delivery completeness, commercial readiness or operational alerting.
