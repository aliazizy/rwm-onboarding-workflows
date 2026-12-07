# Governed appointment-to-follow-up pilot

Branch: `agentic-dev`. Migrations: **0017–0018**. No Azure changes or paid provider calls.

## Scope

The existing conversational appointment assistant collects the client case, recipient,
subject and explicit times. For an adviser inviting a client it now prepares a durable
workflow before showing the confirmation. This is guided request collection, not an
unrestricted language-model planner. Two independent read-only specialists prepare
participant eligibility and the agenda/time snapshot concurrently. They never receive
credentials or independent write authority. External calendar availability is explicitly
reported as **not checked**.

An assigned adviser confirms the prepared revision. A guarded database command
creates the appointment, notification, workflow checkpoint and event receipt in the
same transaction. Clients use existing accept, decline and propose-time controls.
The workflow link in the assistant's success message opens the appointment and
its durable workflow panel. Keep that URL to return after sign-out/restart. Use
Refresh meeting response and transcript after participant responses or notes updates.

After the assigned adviser completes the meeting and saves its transcript using
existing meeting notes controls, refresh the workflow and prepare draft follow-ups.
The existing configured analysis provider is used only with explicit consent; when
AI is disabled the response is clearly labelled guided local excerpts. Provider
errors leave the checkpoint unchanged. Review the draft, edit task titles, choose
owners and deadlines, then explicitly confirm the selected tasks.

## State and authority

`Preparing -> Ready -> WaitingClient -> Confirmed -> Completed -> DraftFollowups -> Done`

Negotiation returns to WaitingClient until acceptance. Declined, cancelled and
expired requests are reflected as terminal states on synchronisation. Refreshing
meeting state is explicit, not a provider webhook or automatic calendar integration.

PostgreSQL is the durable executor/checkpoint store. There is no in-memory waiter,
external workflow engine, autonomous daemon or broadly privileged worker identity.
Each HTTP executor can be replaced: the next authorised request resumes from the
committed checkpoint. Read-only provider work may be repeated after an interrupted
request; business writes may not. This is intentionally the smallest vertical pilot.

Every transition rechecks active user, tenant, case access, assigned-adviser role
and workflow ownership. The agent cannot grant permissions. The client receives
normal appointment/task views, never the adviser's internal workflow payload.
Forced RLS and no direct app-role table grants protect workflow and event tables.

Request confirmation binds the immutable prepared request to its workflow revision
and a server-generated 30-minute expiry. Follow-up confirmation binds the reviewed
payload to the workflow revision, transcript/activity revision and a fresh 30-minute
expiry. Changing saved notes invalidates task confirmation. Re-prepare/re-analyse
with a fresh event key to replace an expired draft. An accepted appointment does
not expire because the request's earlier approval window elapsed.

## Idempotency and audit

Each caller supplies a workflow id and an event key. A transaction advisory lock
serialises creation and transitions. The receipt records actor, action, input,
result and timestamp. Same key + same input returns the original result, after
reauthorisation. Same key + changed input returns conflict. Underlying guarded
meeting commands enforce their own revisions and one follow-up batch per meeting.
Tasks, notifications, checkpoint and receipt all commit or roll back together.

This guarantees one internal effect for a committed command, not exactly-once
execution across an external provider. Outlook/Teams and CRM are not connected by
this pilot. A future write adapter must persist an operation identity before sending,
reconcile unknown outcomes before retrying, and expose pending/failed states.
No automatic external retry or silent provider substitution is implemented.

## Tests and running

Run `PYTHONPATH=. pytest backend/tests/test_appointment_workflows.py` with the
project virtualenv. Fixtures create and drop uniquely named local databases. No
real client data or Azure storage is used. Coverage includes concurrent replay,
lost response followed by process exit after commit, resumption from a new executor,
counterproposal acceptance, stale/expired approval, revoked role, tenant/context
isolation, denied table access, provider failure, invalid task assignment rollback,
stale transcripts and migration upgrade/downgrade.

Apply Alembic head to a local development database before using the new UI. Do not
serve the new endpoints against an unmigrated database. Existing appointment and
classic form workflows remain available. This branch has not been deployed.

## Next hardening increments

Add a real queue/lease worker only when there is asynchronous provider work to own;
use the same restricted context and revision fences. Add an approved model-backed
request parser behind the existing validated schema, without inferring missing
recipients/dates. Add provider-specific reconciliation adapters and automated
workflow discovery/status notifications. Broader onboarding/planning agents should
reuse this execution boundary after the pilot acceptance tests are reviewed.

## Review fixes before first commit

Migration 0018 preserves 0017 and moves authorised reads ahead of mutation receipt
replay. It supports lookup of the original receipt so repeated generated-draft events
return their original result even after another draft is prepared. Consent is a strict
JSON boolean; invalid phases are rejected before analysis. Ready/Preparing workflows
have recovery controls in the UI, and late reload responses are aborted on unmount.
Other staff roles retain the classic appointment path; the governed pilot requires
the assigned adviser. Apply 0018 before serving this version.

## Review validation — 30 October 2026

- Full backend suite: 288 passed (collected before the final populated-upgrade test).
- Focused pilot suite after all review edits: 16 passed, including that upgrade test.
- Frontend unit tests: 29 passed.
- Relationship/assistant browser regressions: 34 passed.
- Type checking, Python compilation, production build and git diff whitespace checks passed.
- No live provider calls, staging deployment or development database migrations
  were performed as part of this review. Migration 0018 is required before serving
  the reviewed API. Migration 0017 remains unchanged from the locally applied pilot.
