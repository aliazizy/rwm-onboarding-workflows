# Tasks, notifications, appointments and role assistance

## Experience

The optional assistant welcomes all existing platform roles once per signed-in session and tenant. It ranks overdue assigned tasks, tasks due today, today's upcoming/in-progress appointment requests or confirmed appointments, and unread personal notifications. Case-based suggestions follow when space remains. Priorities use the browser's IANA timezone, checked on the server; the API defaults to Europe/London. Welcome suggestions refresh on reopening, window focus, every minute and after activity changes. No external model receives activity records for these suggestions. Free-text questions about tasks, today, meetings or notifications use the same verified records.

Activities is available from navigation at `/activities`. Each activity links to its case. Assistant shortcuts open the corresponding tab and record. The assistant may be dismissed; normal forms and dashboard navigation remain available.

## Records and lifecycle

- Tasks: title, case, assignee and calendar due date. Open tasks can be completed only by their assignee; their creator can cancel them. A revision conflict prevents repeated or concurrent actions. Completed/cancelled tasks remain visible as history.
- Appointments: case, title, creator, invited user, explicit timezone-aware start and end. The invited user accepts a future request; both participants see confirmation and can cancel before it starts. Past pending requests display Expired; past confirmed appointments display Past. Neither accepts nor cancels past/started sessions. No video joining, automatic attendance, external calendar or recording integration is implied.
- Notifications: durable in-app messages created transactionally on assignments, appointment requests, and activity status changes. Only the recipient sees or marks a notification as read. They do not send email, SMS or push notifications. Existing document/review events are not automatically added to this notification feed in this release.

## Permissions

Every record belongs to an existing case and tenant. Current case authorisation is evaluated on every list, recipient lookup and action, so revoked grants and removed assignment scope take effect immediately. Staff must have case access. Active AdviserOperator, CaseManager, ComplianceOfficer and TenantAdmin members can create tasks and appointment requests for eligible case users. Auditor cannot create these records but can complete their own assigned work, acknowledge their own notifications and respond to personal appointment invitations. Clients can create only their own tasks or request an appointment with eligible staff. Clients cannot enumerate other clients, assign work to staff, or create arbitrary notifications. Record creators can manage only their own created tasks and appointments; administrator status does not expose everybody's private activity feed.

The existing independent approval and case-edit permissions are unchanged. Activities never approve cases, change intake responses or activate engagements.

## Database and API

Forward migration 0014 (from 0013) adds `auth.workspace_activities` and append-only `auth.workspace_activity_events`. Both enforce forced tenant RLS. Runtime and auth roles have no direct table privileges. Guarded SECURITY DEFINER functions use the NOLOGIN command owner, fixed search paths, explicit context checks, case permissions, recipient validation and row locks. Task/appointment creation and generated notifications commit or roll back together. Status actions compare the activity revision independently of case revisions. Notifications are in-app only; all times are stored as timestamptz and task due dates as date.

- GET /api/activities
- GET /api/activities/recipients/{case_id}
- POST /api/activities
- POST /api/activities/{activity_id}/actions
- GET /api/assistant/briefing?timezone=Europe/London
- POST /api/assistant (optional timezone in body)

All mutations use the existing session and CSRF checks. Personal API responses are no-store. Account/tenant transitions clear the activity form and abort pending UI requests. The backend rechecks permissions independently of displayed buttons.

## Validation and migration

Backend regressions use disposable brades_verify_* databases, never staging data. Coverage includes all five staff roles plus clients, cross-tenant and same-tenant privacy, assignment scope, revocation, direct table denial, missing context, rollback, concurrent completion, appointment timing, local-day boundaries and 0013-to-0014 upgrade/downgrade. Mobile Playwright tests cover all six roles, optional welcome, appointment deep links, confirmation and task creation; those browser tests stub API transport while the backend integration tests exercise real PostgreSQL.

Apply migration 0014 before running this code against an existing database. A downgrade explicitly removes the new activity records; it does not modify existing case or document data.

Run backend tests with `PYTHONPATH=. pytest -q backend/tests/`. Run frontend units with `npm --prefix frontend test`; from frontend run `npm run test:activities` for the mobile activity and onboarding regression suite on dedicated port 3004. Run `npm --prefix frontend run build` for production compilation.

Verified on 23 October 2026: 237 backend tests passed, 24 frontend unit tests passed, 13 mobile browser regressions passed, and the production Next.js build passed. Focused final activity/priority regressions also passed (22 tests). Migration 0014 was applied to local brades_dev; its new activity tables remain empty until users create work. Azure staging was not redeployed.

## Appointment management extension — migration 0015

[Appointment and task management](appointment-and-task-management.md) extends the 0014 baseline with guided assistant scheduling, decline/counterproposal responses, source-linked notifications, assigned-adviser completion/notes, separately configured transcript AI drafts and atomic selected follow-ups. It also adds explicit open-task owner/deadline editing. The earlier action list and lack of transcript support describe 0014 only; apply 0015 before using the extended code. External calendars, email delivery and recording remain separate integrations.
