# Brades Onboarding Backend Service

FastAPI multi-tenant onboarding backend service built on PostgreSQL with forced Row-Level Security (RLS).

## Architecture & Security Boundaries

- **`brades_app_user` (Runtime Pool):** Connects to `DATABASE_URL` using Psycopg v3 (`psycopg_pool.ConnectionPool`). Validates role identity, absence of superuser/bypassrls, and absence of schema/table grants on `auth.user_accounts` at pool startup.
- **`brades_auth_user` (Auth Pool):** Connects to `AUTH_DATABASE_URL` using Psycopg v3 (`psycopg_pool.ConnectionPool`). Validates role identity, absence of superuser/bypassrls, and absence of table grants on `tenants` at pool startup.
- **Bootstrap Superuser:** Used only by offline migration and provisioning CLI scripts (`backend/scripts/db.py`), never loaded by the FastAPI application.
- **Alembic Version Isolation:** The Alembic version table is isolated in the `alembic` schema (`alembic.alembic_version`) to preserve the exact table count and strict Row-Level Security policies in `public`.
- **Frozen Baseline Verifier:** Compares schema-only `pg_dump` output for `public` and `auth` against a disposable reference database built from the checksum-verified packaged baseline. Includes complete function bodies/signatures, triggers and enabled state, columns/defaults/types, constraints, indexes, policies (including roles and WITH CHECK), sequences, ownership, and ACLs including column grants. Ignores data, SQL object comments, Alembic metadata and random pg_dump safety nonces. The target is read-only; a mismatch prevents stamping.
- **Strict Database-Name Guard:** Requires exact `brades_dev` for development and regex `^brades_verify_[a-zA-Z0-9_]+$` for verification databases. Dropping `brades_dev` is strictly refused.

---

## Setup & Quickstart

### 1. Prerequisites

- Python 3.12 for the supplied dependency lock (verified on macOS; regenerate and test for a different Python/platform target)
- PostgreSQL 16 with a matching-major `pg_dump` available on PATH
- Bootstrap role able to create disposable reference databases for schema verification

### 2. Environment Configuration

Copy `.env.example` to `.env` in the repository root:

```bash
cp .env.example .env
```

Ensure `.env` contains:

```env
APP_ENV=development
SECRET_KEY=your-32-character-secret-key-for-sessions
DATABASE_URL=postgresql://brades_app_user@localhost:5432/brades_dev
AUTH_DATABASE_URL=postgresql://brades_auth_user@localhost:5432/brades_dev
BOOTSTRAP_DATABASE_URL=postgresql://localhost:5432/postgres
```

### 3. Install Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r backend/requirements.lock
python -m pip check
```

### 4. Cluster Roles & Development Database Bootstrap

Run the database CLI to bootstrap cluster roles and initialize `brades_dev`:

```bash
# 1. Bootstrap cluster roles (database/00_roles.sql)
python3 backend/scripts/db.py bootstrap-roles

# 2. Create the development database
python3 backend/scripts/db.py create-db brades_dev

# 3. Apply baseline migration 0001
python3 backend/scripts/db.py migrate --db brades_dev --target 0001

# 4. Verify baseline schema conformance
python3 backend/scripts/db.py verify-baseline brades_dev

# 5. Apply subsequent migrations before starting the application
python3 backend/scripts/db.py migrate --db brades_dev --target head
```

### 5. Start FastAPI Server

```bash
uvicorn backend.app.main:app --reload --port 8000
```

---

## Verification Endpoints

- **Process Liveness:**
  ```bash
  curl http://localhost:8000/health
  # {"status": "ok", "app_env": "development", "app_name": "Brades Onboarding Platform"}
  ```

- **Database Readiness:**
  ```bash
  curl http://localhost:8000/health/ready
  # {"status": "ready", "database": {"app": "ok", "auth": "ok"}}
  ```

---

## Running Tests

### 1. Run All Backend Tests (Health & Migration Suites)

```bash
python3 -m pytest backend/tests -v
```

This automates:
- `test_health.py`: Liveness and dual-pool readiness checks (healthy and simulated degradation).
- `test_migrations.py`:
  - `test_database_name_gate`: Enforces `brades_dev` and `brades_verify_*` prefixes.
  - `test_empty_database_migration_and_schema_tests`: Fresh DB creation, `alembic upgrade head`, schema baseline check, and the 23 tenant isolation tests.
  - `test_baseline_stamp_and_no_op_upgrade`: Direct SQL application, baseline schema verification, `alembic stamp 0001`, no-op upgrade check, and the 23 tenant isolation tests.
  - `test_stamp_fails_on_unverified_database`: Rejection of stamping unverified schemas.
  - `test_schema_drift_detection`: Refuses count-preserving RLS bypasses, removed/disabled guards, changed columns/defaults/checks, missing indexes, altered function bodies and unauthorized grants.
  - `test_alembic_migration_rollback_on_failure`: Executes a failing Alembic migration and verifies the canary table and revision update roll back.

### 2. Run Direct Tenant Isolation Schema Suite

```bash
BRADES_TEST_DB=brades_verify_20261019_01 python3 tests/test_tenant_isolation.py
```

## Rebuilding the dependency lock

`requirements.txt` contains direct pinned backend dependencies. `requirements.lock`
is resolved from that file in a clean Python 3.12 environment, with hashes for
transitive dependencies. It is not a freeze of a global or Conda environment.

```bash
python3.12 -m venv /tmp/brades-lock-build
/tmp/brades-lock-build/bin/python -m pip install pip==24.0 pip-tools==7.4.1
/tmp/brades-lock-build/bin/pip-compile --generate-hashes --strip-extras --no-emit-index-url --no-emit-trusted-host --output-file=backend/requirements.lock backend/requirements.txt
```

Install the regenerated lock in another fresh environment with `--require-hashes`,
run `pip check`, and run the full backend suite before committing it. No local
file URLs, credentials, or packages unrelated to the backend belong in the lock.

Baseline verification needs a compatible `pg_dump` client and administrative
CREATE DATABASE rights. It creates and removes only its own unique
`brades_verify_reference_*` database, comparing both dumps with the same client
and server. It is intended for adopting baseline 0001, not verifying a database
after later migrations. Global role membership and reference-table contents are
outside this schema-only comparison and need their own checks.

## Guarded commands and login execution

Migration `0003` enforces case assignment, portal grants, and account status in
all five guarded SQL mutation commands. Upgrade existing databases before
serving application traffic:

```bash
python3 backend/scripts/db.py migrate --db brades_dev --target head
```

Login attempts acquire transaction-scoped advisory locks for the normalized
email and client IP in a consistent order. The locks cover throttle checks,
password verification, and committed attempt recording across server workers.
Requests sharing an account or IP are serialized; unrelated logins can proceed
concurrently. Invalid credentials are raised only after failure records commit.

Authentication, case, and UI route handlers run as synchronous FastAPI endpoints
in its worker pool so PostgreSQL and Argon2 work cannot block the event loop.
Request-body parsing remains in asynchronous dependencies.

The baseline comparator canonicalizes unordered policy roles and ACL grantees.
Policy expressions, privilege lists, grant options, and complete function
bodies are compared exactly so changes to those definitions still fail closed.

## Invitation and intake security

Migration `0005` adds a unique issued-invitation constraint for each tenant,
case, and normalized recipient email. When upgrading an existing database with
multiple issued links for the same recipient and case, it retains the newest
link and revokes the older links. Issuance also holds a transaction advisory lock
for that recipient while revoking and replacing the link.

Invitation acceptance returns an `EXPIRED` result so its transaction can commit
the status change before the HTTP handler reports `410 Gone`. Existing-account
registration verifies the password before accepting or creating a session.
Outbox reads require staff access to each case, and invitation issuance requires
a staff actor authorized to edit that case. Intake reads enforce case access in
the shared service; browser draft saves send explicit nulls for cleared fields.

Upgrade to `0006` before serving this version. The Phase 3 integration tests
create, migrate, and remove their own `brades_verify_*` database.


### Forward repair for deployed Phase 3 schemas

Migration `0006` installs the durable invitation outbox and workflow intake-only
trigger when an existing database has already applied the original `0004`. It
also refreshes the approval command's pinned-workflow policy checks. Existing
outbox rows are preserved. Both new installations and upgraded databases require
a matching, nonempty tenant context for outbox reads, inserts, and deletes.

Run `python3 backend/scripts/db.py migrate --db brades_dev --target head`
before starting the updated application. Revision checks alone cannot detect
objects missing because an already-applied migration was edited.

Downgrading `0006` keeps these shared `0004` objects and the strict isolation
policy intact; it does not delete persisted invitations or weaken isolation.
Historical messages held only in the old process-local outbox cannot be recovered
by a database migration.


## Phase 4: document collection (first slice)

Migration `0007` adds private PostgreSQL-backed file storage and guarded upload
and download commands. This local implementation keeps metadata, content, case
revision, and audit event in one transaction. Upgrade to head before running it.

- Open `/documents/{case_id}` from the intake screen for the pinned-workflow
  required-document checklist, uploads, protected downloads, and replacement history.
- `GET /api/cases/{case_id}/documents` returns the checklist and all versions.
- `POST /api/cases/{case_id}/documents` accepts a raw PDF, PNG, or JPEG body with
  query parameters `expected_revision`, `category`, `file_name`, and optional
  `predecessor_id`. Include the session cookie and `X-CSRF-Token` header.
- `GET /api/cases/{case_id}/documents/{document_id}/download` rechecks case access
  and returns a private attachment. Blob-table access is denied to the runtime role.

Files must be nonempty and at most 5 MiB. Declared types must match their file
signatures; filenames cannot contain paths or control characters. These checks
are not full document parsing or malware scanning. Downloads use attachment,
no-store, nosniff, and sandbox headers. Use synthetic files for local testing.
Uploads are permitted only for authorized editors while the case is editable.
Concurrent edits fail with 409; an explicit replacement preserves its predecessor
and document family. Failed transactions leave no metadata, content, or audit
changes. Uploaded evidence is not marked approved.

Remaining work includes formal case review/correction and resubmission, provider-backed verification and legal e-signatures, and production storage/scanning integration. The core submission and
approval guards remain in place; this slice does not enable engagement activation.

`0007` downgrade removes private file content. Do not downgrade a database with
files you need to retain without exporting/backing up those files first.


## Adviser document review and correction requests

Migration `0008` adds an immutable review record for each document version.
The signed-in staff member must have an active `AdviserOperator` or `CaseManager`
role, case-edit authorization, and be the engagement's currently assigned adviser.
Tenant-wide access alone does not grant review authority. Clients, auditors, and
administrators without the operator role cannot decide documents. Assignment and
revocation are checked again inside the guarded SQL command.

- `/document-reviews` and `GET /api/document-reviews` show current, undecided
  documents for the adviser's assigned editable cases. The workspace links to it.
- `POST /api/cases/{case_id}/documents/{document_id}/review` accepts JSON with
  `expected_revision`, `decision` (`Accepted` or `ChangesRequested`), and `reason`.
  The session cookie and CSRF header are required. Replacement requests require a
  nonblank reason of at most 2000 characters.
- The document screen and its GET API show the decision, reason, reviewer, date,
  and exact document hash. Clients see a changes-requested summary and can replace
  the file; they cannot edit or create review decisions.
- Replacements retain the predecessor, review and correction-request identifier.
  A replacement starts as `AwaitingReview`, including when its predecessor was
  accepted. The old request shows when its replacement has been received.

A document version receives one final decision. Duplicate decisions and stale
case revisions return 409. Reviews and uploads share the case lock, revision and
transactional audit chain. Failed transactions persist no decision or audit event.
Raw review-table reads and writes are denied to the runtime role; authorized
reads and decisions use narrow database functions. UI reasons are escaped.

This evidence collection review happens while a case is `Draft`, `InProgress`,
or `ChangesRequested`; submitted and finalized cases remain locked. Evidence
acceptance does not approve onboarding or activate an engagement. Formal case
corrections and resubmission use the formal review workflow described below.

Upgrade existing development databases to head before running this version.
Downgrading `0008` removes its review ledger; uploaded files remain intact.


## Participants, local acknowledgements, and submission completeness

Adviser review was committed as `b80b057`. Migration `0009` adds guarded
participant management and document acknowledgements and strengthens the existing
`cmd_submit_case` path. New cases use immutable wealth workflow v2; existing
workflow-v1 cases keep their pinned forms, signer policy, and evidence requirements.
No existing workflow version is rewritten or automatically migrated.

Open `/submission/{case_id}` through **Review and submit** on the intake or
document screen. It shows actionable missing items, participants, acknowledgements,
and an enabled submission button only when the editable case is complete.

- `GET /api/cases/{case_id}/submission-requirements` returns missing codes,
  plain-language blockers, participants, signature requirements, and readiness.
- `POST /api/cases/{case_id}/participants` adds a joint member or representative.
  It requires an authorized operator and an expected revision. Verification and
  signer flags derive from the pinned workflow rather than client-supplied flags.
  Existing case invitations can invite each participant to the shared case.
- `POST /api/cases/{case_id}/participants/{participant_id}/acknowledgements/{document_id}`
  requires `expected_revision`, `typed_name`, and `acknowledged: true`. The caller
  needs an active editable portal grant and an account email matching that
  participant's profile. Operators cannot acknowledge on someone else's behalf.

Acknowledgements are **local demo records, not legal e-signatures**. They capture
actor, participant, full name, document ID, exact hash, timestamp and notice version.
A replacement, even with identical bytes, requires a fresh acknowledgement. Runtime
roles cannot directly insert signature records. Integrate a legal e-signature
provider before using this mechanism for binding agreements.

The database rechecks all saved field types, required values, options, length and
numeric constraints against the pinned form. It supports legacy string requirement
arrays and object-based document/check requirements. It enforces participant and
signer enrollment, verification status, required document acceptance (when policy
requires it), and current-version signatures. SQL command calls cannot bypass the
checks by skipping the API. Missing items yield structured 422 responses; stale
revisions yield 409. Participant and acknowledgement commands append audit events
and share the case lock with submission.

Submission records a snapshot and revision atomically, makes intake/evidence
read-only, and leaves the engagement `PENDING_ONBOARDING`. Intake-only cases still
cannot activate engagements. Verification results are never client-editable;
production provider integration remains separate. Development smoke data uses
explicit `SYNTHETIC_TEST` verification fixtures in a dedicated synthetic tenant.

Upgrade to migration `0009` before starting this version. Downgrade restores the
previous evaluator and signature-write permissions; it does not delete participant
or acknowledgement history.

### Standalone frontend invitation links

When serving Next.js on a separate public origin, set `PUBLIC_APP_URL=http://127.0.0.1:3000` in the backend environment (use the HTTPS portal origin in production). Invitation URLs and local outbox messages use this trusted origin. Leaving it unset preserves the backend HTML UI origin. Restart the backend after changing it.

### Brades assistant

`POST /api/assistant` requires a signed-in session, selected tenant and CSRF token. It only reads authorised onboarding records. Optional `case_id` is checked through the same case permissions as the normal screens. The assistant cannot mutate cases, approve evidence or create signatures.

Without a provider it returns clearly labelled **guided** answers based on live records. For generated answers, configure `AI_ENABLED=true`, `AI_API_KEY`, `AI_MODEL` and `AI_BASE_URL` (an OpenAI-compatible `/v1` endpoint) in the backend environment. Provider requests include the question and a minimal authorised checklist snapshot, not raw uploads, intake answers or credentials. A provider failure returns labelled guided help. Do not enable a third-party provider until its data handling is suitable for the deployment. Model credentials stay on the backend; no provider calls are made in guided mode.


## Formal review, corrections, and controlled activation

Apply migration `0010` before serving this version. Open **Case reviews** in the
staff dashboard or the **Case review** tab on a case. Clients can read their own
review decisions and correction history from the same case tab.

1. A CaseManager or TenantAdmin assigns an active reviewer (AdviserOperator or
   CaseManager) and a separate ComplianceOfficer to a submitted case.
2. Only the assigned reviewer can begin review. This freezes the current revision
   and evidence snapshot. Reassigning an active review invalidates that snapshot
   and returns the case to Submitted so the new reviewer must begin again.
3. The assigned reviewer or designated compliance officer can request corrections
   with a client-visible reason. ChangesRequested reopens permitted intake and
   evidence edits. Clients must provide a meaningful response and satisfy the
   complete submission checklist before resubmitting. Replaced documents require
   fresh review and acknowledgement.
4. The reviewer begins a fresh review of the resubmission. Only designated,
   independent compliance can approve the exact current revision and snapshot.
   Approval revalidates the stricter approval requirements and atomically records
   the decision and activates the engagement. Failed or concurrent duplicate
   requests cannot partially activate an engagement.

Original preparers, current or previous reviewers, and evidence contributors
cannot approve their own work. Tenant scope, case permissions, active memberships,
CSRF, optimistic revisions, snapshot checks, and separation of duties are enforced
at the API and guarded database-command boundary. Runtime accounts cannot write
review history or invoke private legacy command implementations. Clients see the
immutable decision timeline but cannot assign reviews or approve cases.

Existing pinned intake-only cases remain intake-only and cannot activate an
engagement. For a new full onboarding journey, a CaseManager or TenantAdmin must
explicitly select **Full onboarding** when creating the case. This publishes and
pins a separate `wf_wealth_full` workflow; it does not rewrite existing versions.
Local acknowledgements and synthetic verification fixtures remain demonstration
mechanisms, not production e-signature or KYC integrations.


## Private Azure document storage (migrations 0011–0013)

New Azure resources for local Brades development:

- Subscription: `6c82e3fc-8ec1-4374-bc33-f2e6c23db338` (Pay-As-You-Go).
- Resource group: `brades-rg`, UK South.
- Storage account: `bradesdocsc770a140ac`, StorageV2, Standard_LRS, Hot.
- Container: `documents`, anonymous access disabled at both account and container.
- Shared-key authorization disabled; HTTPS required, minimum TLS 1.2.
- Firewall defaults to Deny, no trusted-service bypass; only the configured
  development public IP is allowed. This is an authenticated, firewall-restricted
  public endpoint, **not a Private Link endpoint**. Update the allowlist when your
  development IP changes. Deploy Private Link/VNet routing for private-only
  production networking.
- Blob versioning and 14-day blob/container soft delete are enabled. These are
  recovery protections, not an immutable retention policy or a complete backup.
- The signed-in development user has Storage Blob Data Contributor scoped to the
  documents container. Production must use the backend's managed identity with
  that container-scoped role, not a developer login or an account key.

Configure the backend (never the browser):

```dotenv
DOCUMENT_STORAGE_BACKEND=azure
AZURE_STORAGE_ACCOUNT_URL=https://bradesdocsc770a140ac.blob.core.windows.net
AZURE_STORAGE_CONTAINER=documents
AZURE_STORAGE_AUTH_MODE=cli
```

Run `az login` as the authorized development user. In staging/production set
`AZURE_STORAGE_AUTH_MODE=managed_identity`; optionally provide
`AZURE_STORAGE_MANAGED_IDENTITY_CLIENT_ID` for a user-assigned identity. The
service deliberately uses a single explicit credential type, not a chain that
could silently fall back to an unintended identity. No account keys, connection
strings, SAS tokens or public file URLs are stored or returned.

Apply migrations through `0013` before restarting the backend. `postgres` remains an
explicit offline/test upload mode. Existing PostgreSQL payloads are not deleted
or automatically migrated; downloads continue to resolve their original storage
provider. Setting Azure mode never silently falls back to PostgreSQL on failure.

PostgreSQL continues to own tenant/case permissions, metadata, SHA-256, exact
version identifiers, replacement history, acknowledgements and adviser decisions.
The guarded Azure prepare command reuses all existing SQL upload validation.
It stages metadata under the case lock; the private immutable blob is uploaded
before the database transaction commits. Payload bytes pass through SQL
for validation/hash calculation; Azure mode never inserts them into PostgreSQL
payload tables, avoiding payload WAL and dead-tuple accumulation. Downloads authorize
in PostgreSQL before cloud access, use the server's fixed account/container, and
verify both byte length and SHA-256 before returning attachment bytes with
`no-store`, `nosniff` and sandbox headers. Blob prefixes are organizational;
backend authorization provides tenant isolation. Raw runtime document inserts and locator writes are
forbidden. The database download resolver also checks that every Azure locator
exactly matches its tenant, case, document ID and hash, and bounds payload size
before cloud I/O. Existing case snapshots and document signatures remain valid.

Azure and PostgreSQL do not share a distributed transaction. A storage failure
rolls back metadata, supersession, revision and audit. A crash, lost write response
or database commit failure can leave a private unreferenced blob. It is never
accessible through a document endpoint without committed authorized metadata.
Do not immediately delete after an ambiguous commit: the database may have
committed successfully. The read-only reconciliation command reports missing
payloads and unreferenced current blobs older than a 24-hour grace period:

```sh
python -m backend.scripts.audit_document_blobs --db brades_dev
```

It requires a bootstrap database connection and Azure data access; it never runs
inside FastAPI and never deletes objects. Check ambiguous transaction outcomes
and backups before any manual orphan cleanup. Do not point multiple independent
databases at the same container when interpreting orphan reports. Soft-deleted
objects and historical Azure versions are not included in this inventory.

Downgrades of `0011`, `0012` and `0013` refuse while any Azure-backed metadata exists, rather than
stranding files. Restore and verify payloads in PostgreSQL before downgrading.
The regression suite uses disposable databases and deterministic fake Blob I/O;
it cannot write to the live account even if local `.env` enables Azure. Real
cloud smoke checks use synthetic PDFs only. Storage, operations and recovery
copies are metered Azure resources; the account is not guaranteed to be free.


## Azure staging packaging

See [the staging runbook](../infra/staging/README.md) for non-root Linux images,
private data networking, managed identities, isolated migrations and explicit
future deployment steps. [The compatibility report](../infra/staging/compatibility-report.md)
records actual Azure PostgreSQL validation separately from compiled-template
checks. Do not run the synthetic compatibility runner against application data.
