# Core schema verification

Verified 19 October 2026 against local PostgreSQL using a new database:
`brades_verify_20261019_01`.

Applied `database/00_roles.sql`, then `database/01_core_schema.sql` with
`psql -v ON_ERROR_STOP=1`. This is a fresh-schema bootstrap, not an upgrade
migration. The legacy `01_schema_v1_0_2.sql` and `brades_test` were not migrated.
Role definitions are cluster-wide; the bootstrap normalizes the three named
Brades roles. Database tables, functions and synthetic fixtures are isolated.

## Run

Use a bootstrap PostgreSQL user able to create databases and roles. Normal `PG*`
connection settings are supported; runtime tests connect as `brades_app_user`.

```sh
python3 -m venv /tmp/brades-schema-verify-venv
/tmp/brades-schema-verify-venv/bin/pip install -r tests/requirements.txt
createdb brades_verify_unique_name
psql -v ON_ERROR_STOP=1 -1 -d brades_verify_unique_name -f database/00_roles.sql -f database/01_core_schema.sql
BRADES_TEST_DB=brades_verify_unique_name /tmp/brades-schema-verify-venv/bin/python tests/test_tenant_isolation.py
```

The runner refuses database names outside `brades_verify_*`. It never truncates
or drops a database. Each test uses fresh synthetic tenants and unique users;
fixtures remain for inspection. Run the suite sequentially: two corruption tests
use bootstrap-only, session-local trigger bypass to verify defense in depth.
Application operations always use a real connection as `brades_app_user` and
transaction-local tenant/user context. Bootstrap fixture connections use an
explicit session tenant because the evidence trigger itself enforces RLS.

## Coverage

23 tests cover:

- Restricted command ownership, fixed search paths, no public execution, forced
  tenant RLS on all 22 tenant tables.
- Credential isolation, denied direct role/state/approval/audit writes, immutable
  published workflow versions and denied access to internal helper functions.
- Missing tenant context, context reset after commit and rollback, cross-tenant
  reads/writes, inactive and unrelated actors.
- Case/party/participant constraints, nonexistent verification subjects, joint
  checks and correctly scoped portal grants.
- Client submission, operator review, distinct compliance approval and atomic
  engagement activation.
- Required checks, participants, documents, current signatures, matching document
  hashes, required responses and revoked client access.
- Null/stale inputs, snapshot mismatch, unchanged case/engagement/approval/audit
  state after failure, evidence immutability after review starts.
- Sanctions override rejection despite a misleading category label; legitimate
  dual-authorized alternative evidence and refreshed review snapshots.
- Two genuinely simultaneous approval connections: observed database lock wait,
  exactly one committed approval. Also approval racing an evidence update.
- Audit chain verification and detection of bootstrap-injected tampering.
- Webhook uniqueness on duplicate provider event delivery.

This verifies the database onboarding slice, not a complete application or a
regulatory certification. Request authentication and safe context assignment
remain the application server's responsibility. Dedicated PEP/EDD workflow,
provider callback authentication/recovery, external audit anchoring and an
upgrade path for existing databases remain separate work.
