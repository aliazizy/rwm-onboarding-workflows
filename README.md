# RWM: governed wealth-onboarding workflows

A portfolio application for a wealth-adviser/client onboarding application: structured fact-find, evidence collection, document extraction for human review, role-scoped case work and a durable appointment-to-follow-up pilot.

**RWM is the public presentation name requested by the author.** This is a separately prepared portfolio release; the original development project is unchanged. Internal `brades_*` database roles, protected database-name guards, protocol identifiers and baseline checksums remain intact so a branding change cannot silently alter security or migration behavior.

This is staging/pilot work. Its engineering evidence and deployment boundaries are described below.

## Screenshots

![Fictional client workspace](docs/images/client-workspace.jpg)

![Saved, versioned client intake](docs/images/client-intake.jpg)

Screenshots use only the isolated portfolio database and reserved-domain fictional accounts.

## Why this project is useful

An adviser-assisted workflow crosses several authority boundaries: a client supplies information, an assistant proposes interpretations, an operator reviews evidence, and a different authorized person approves sensitive changes. The engineering problem is preserving those boundaries when requests are retried, the underlying record changes, or a user loses access.

RWM keeps write authority in guarded application/database commands. Model output is a proposal, not permission to update arbitrary fields or approve a case.

## Implemented scope

| Area | Evidence in the source |
| --- | --- |
| Client onboarding | Versioned intake, save/resume, invitations, supporting documents and submission requirements. |
| Roles and tenancy | Separate authentication/runtime database roles, forced PostgreSQL row-level security, case assignments and portal grants. |
| Document extraction | Bounded parsing, structured suggestions, source/page references and explicit selection/edit/confirmation before persistence. |
| Human authority | Consent, declarations, risk preferences, formal approval and activation are not delegated to the extraction model. |
| Case review | State/revision checks, permission-aware controls, review snapshots and separate compliance approval. |
| Relationship work | Appointments, meeting notes, follow-up drafts and user-confirmed tasks. |
| Durable pilot | PostgreSQL checkpoints, revision/expiry-bound confirmations, replay receipts and atomic writes. |
| Delivery | FastAPI backend, Next.js/React/TypeScript frontend, Alembic migrations and regression tests. |

The project does not implement production LangGraph. The separate family-office Gemini demonstrator is a different project and must not be presented as this application's production runtime.

## Architecture

```mermaid
flowchart TD
    Client[Client or adviser interface] --> Proxy[Next.js same-origin proxy]
    Proxy --> API[FastAPI authentication and case permissions]
    API --> Auth[Restricted authentication database role]
    API --> Runtime[Restricted runtime database role]
    Runtime --> Commands[Guarded SQL commands and forced RLS]
    Commands --> Case[Versioned case, evidence and approval records]
    API --> Extract[Optional bounded extraction provider]
    Extract --> Draft[Source-linked suggestions]
    Draft --> Human[User edit and explicit confirmation]
    Human --> Commands
    API --> Pilot[Concurrent read-only specialists]
    Pilot --> Review[Revision-bound adviser confirmation]
    Review --> Executor[PostgreSQL checkpoint and receipt transaction]
    Executor --> Tasks[Appointment or reviewed follow-up tasks]
```

### Appointment pilot: what it actually does

Two read-only specialists prepare participant eligibility and the agenda/time snapshot concurrently. This is guided request collection, not unrestricted autonomous planning. The specialists do not have independent write credentials.

```text
Preparing → Ready → WaitingClient → Confirmed → Completed → DraftFollowups → Done
```

An authorized adviser confirms a specific prepared revision. The server rechecks the user, tenant, case, assignment, workflow ownership and approval expiry before committing the appointment and receipt together.

After a meeting, transcript analysis requires explicit consent. When AI is disabled, the source documents describe a clearly labelled guided-local-excerpt path. Provider failure leaves the checkpoint unchanged. Follow-up tasks are reviewed and confirmed before creation.

Same event key and same input can replay the committed result after authorization is rechecked. Changed input conflicts. The internal transaction protects committed effects; this is not a claim of exactly-once execution across external services.

**External calendar availability, Outlook/Teams and CRM adapters are not connected by this pilot.** It has no background daemon or independent durable workflow service. A subsequent authorized request resumes from the database checkpoint. The pilot documentation states that this branch has not been deployed.

## Source map

```text
backend/app/               FastAPI routes, access controls and domain services
backend/alembic/           Versioned migrations and packaged baseline
backend/scripts/db.py      Guarded local database/bootstrap CLI
backend/scripts/schema_baseline.py  Baseline comparison and drift checks
backend/tests/             Backend regression tests for the included local workflows
database/                 Schema, RLS, guarded commands and migration SQL
frontend/src/              Next.js interfaces and same-origin API handlers
frontend/tests/            Framework-light TypeScript regression tests
frontend/public/           Static interface assets
tests/                    Direct schema/tenant-isolation verification
docs/                     Selected implementation and pilot notes
```

The selected original implementation notes retain historical Brades identifiers. They are source-project documentation, not fresh verification results for this candidate.

## Local setup: isolated environment only

This application needs PostgreSQL; it does not include a credential-free browser mock. A clean temporary Python environment, PostgreSQL 16 cluster and installed frontend dependencies were used for this review. No existing database or cloud service was used.

Prerequisites from the backend documentation are Python 3.12 for the supplied lock file, PostgreSQL 16 with matching-major `pg_dump`, a dedicated local cluster, and Node.js compatible with the pinned Next.js version.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r backend/requirements.lock
cp .env.example .env
```

Use your own local secret and configure local connections. Keep all AI and voice flags false for an offline review. Do not use cloud credentials, client records or an existing development cluster for initial portfolio verification.

The database CLI reads process environment variables; merely copying `.env` does not configure that CLI. Set `BOOTSTRAP_DATABASE_URL`, `DATABASE_URL` and `AUTH_DATABASE_URL` for a **dedicated disposable cluster**, then follow [backend setup notes](backend/README.md). Provisioning normalizes cluster-level roles, so database-name guards alone do not isolate it from other applications on a shared cluster.

The verified local sequence is role bootstrap, development database creation, migration to head and synthetic fixture provisioning. These steps were run only against a new isolated cluster on port 58416. The included `scripts/seed_portfolio.py` refuses other hosts, ports or bootstrap identities; it creates fictional adviser/client accounts in that cluster. No initialized database is shipped.

The backend can then be started on the proxy's default port:

```bash
.venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port 8001
```

In another terminal:

```bash
cd frontend
npm ci
npm run dev
```

The Next.js interface defaults to `http://127.0.0.1:3000`; the API proxy defaults to `http://127.0.0.1:8001`. `API_BACKEND_URL` can select another backend origin. CORS changes are not a substitute for the same-origin proxy and server-side permission checks.

## Verification performed for this candidate

| Check | Result |
| --- | --- |
| Frontend regression tests | **29 passed**, including permissions, stale responses, proxy boundaries, CSRF handling and upload limits. |
| Next.js route type generation | Passed using the installed Next.js CLI. |
| TypeScript checking | Passed after route type generation and presentation-label changes. |
| Python syntax | Parsed successfully across the copied Python source; this is not a backend runtime test. |
| Limited credential-pattern scan | No matching API-key/private-key patterns in the candidate source. Not a comprehensive data or Git-history audit. |
| PostgreSQL integration / RLS tests | **282 backend tests passed** against a new PostgreSQL 16.14 cluster on port 58416, including migrations, isolation and the workflow pilot. |
| Production build / browser walkthrough | Clean dependency install and standalone production build passed; adviser/client sign-in, tenant selection, draft save/revision and resumed client view verified. |
| Live models / Azure services | Not called. |

Frontend test command used:

```bash
cd frontend
node --import tsx --test tests/*.test.ts
NEXT_TELEMETRY_DISABLED=1 node node_modules/next/dist/bin/next typegen
node node_modules/typescript/bin/tsc --noEmit
```

For the backend, use the isolated cluster and documented environment to run tests such as `backend/tests/test_appointment_workflows.py`. Those fixtures create and remove uniquely named verification databases and require suitable local bootstrap rights. Older counts in copied source documentation are historical results, not passes obtained by this release review.

## Release boundaries and remaining work

- Original environment files, local/staging credentials, customer artifacts, transcripts, recordings, Git history and cloud deployment configuration are excluded.
- Cloud deployment-only tests are excluded with their omitted infrastructure. This is a local application source candidate, not a complete Azure deployment package.
- Public interface labels and active icons use RWM; legacy brand assets are removed. Historical database/protocol identifiers and frozen SQL remain unchanged.
- No real client KYC, CRM, legal e-signature, banking, market data or external calendar service is claimed as connected.
- The local tests and browser checks are engineering evidence, not an independent security or regulatory audit. Live provider and Azure deployment verification remain separate.
- Public publication is pending confirmation that the author owns the source or has the owner’s permission to release it. The included [MIT License](LICENSE) is the proposed release licence; no public repository has been created.

## Release verification details

The supplied dependency lock was refreshed from the pinned requirements because the earlier lock omitted current Azure, PDF-reading and image dependencies. The refreshed hash-locked dependencies installed successfully in a temporary Python 3.12.14 environment. The wrong-role health test now uses the configured bootstrap/authentication DSNs instead of a hardcoded shared local server.

The final backend run reported **282 passed, 6 warnings**. The 29 frontend tests and type checks passed. A clean frontend install removed the earlier standalone tracing warning caused by linking dependencies outside the project. The standalone server was checked with its static/public assets copied into the standalone output.

Fictional local walkthrough accounts are `adviser@rwm.example` and `client@rwm.example`, using the demo-only password `RwmDemo!2026-Local`. These are created only by the guarded seed script. Do not use these accounts or password for a public deployment. All temporary application services and the isolated PostgreSQL cluster were stopped after verification.

## Continuous integration

GitHub Actions runs the backend regression suite against a disposable PostgreSQL 16 service, plus frontend tests, type checking and a production build. Test database credentials are CI-only fixtures, not production secrets. No live AI or Azure service is called.
