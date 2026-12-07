# Brades OS: module progress and development roadmap

Status date: 24 October 2026. Consolidated with [Phase 1 evaluation baseline v1.0](phase-1-evaluation-baseline.md). Implementation progress is unchanged by business decisions.

## Scope and evidence

This document maps the three supplied module matrices to the current Brades application. BUILD means Brades develops the capability. API means a third party supplies the core service and Brades develops the connector, permissions, mapping, synchronisation and experience around it. Each matrix contains six BUILD functions and four API functions: 18 BUILD functions and 12 API function entries overall. Shared providers may fulfil several entries; these are not necessarily 12 separate contracts.

Baseline: local develop commit `205757d`; last verified Azure staging release `3342e7b`, PostgreSQL migration `0014`. The newer commit adds demo tests, recording tooling and documentation. This assessment uses the code and previously verified release evidence; it is not a fresh live Azure inspection. Implemented means working prototype/staging functionality, not production certification. Older Fidelity prototypes, screenshots and presentation assets are not evidence that a function exists in this Brades backend.

Supporting sources: [original development plan](development-plan.md), [activities and role assistant](activities-and-role-assistant.md), [staging release report](../infra/staging/deployment-3342e7b.md), [intake assistant](intake-assistant.md). The original numbered development phases describe the earlier onboarding implementation; the roadmap below is a new expansion roadmap.

## Module 1: Onboarding and KYC

### BUILD: Brades-owned capabilities

| Function | Current progress | Remaining development  Pilot disposition |
|---|---|---|---|
| Client and entity fact-find intake | Individual intake implemented: versioned forms, validation, save/resume, chat guidance and reviewed AI extraction. | Company, trust and other entity journeys; conditional questions; ownership and linked participants. | Individual pilot only; household/entity expansion deferred; CRM feasibility first. |
| KYC risk scoring model | Not built as the proposed scoring engine. Verification and approval requirements provide a foundation. | Versioned scoring, entity/jurisdiction weighting, explanations, review thresholds and controlled overrides. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |
| Case management and RM delegation | Core implemented: adviser and review assignment, corrections, resubmission, tasks and compliance approval. | RM handover, temporary cover, workload allocation and escalation. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |
| Client and entity data model | Foundation implemented: tenants, parties, people, participants, engagements and cases. | Full household, company, trust, beneficial-owner and relationship structures. | Individual pilot only; household/entity expansion deferred; CRM feasibility first. |
| Ongoing KYC refresh and trigger logic | Not built. | Review schedules, expiry tracking, material-change triggers, screening events and refresh cases. | Active-client screening monitoring proposed; full refresh design/sign-off outstanding. |
| Onboarding progress dashboard | Core implemented: role views, case states, progress and next steps. | Operational ageing, bottlenecks, workload and cross-case reporting. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |

### API: third-party integration capabilities

| Function | Current progress | Remaining integration  Pilot disposition |
|---|---|---|---|
| Identity verification: biometric/document | Not integrated. Requirements and result records exist; demonstrations use synthetic verification results. | Provider session flow, callback verification, evidence mapping, retries and exception review. | Veriff preferred sandbox candidate; capability/processing approval pending. |
| AML, sanctions and PEP screening | Not integrated. Submission and approval guards provide a foundation. | Screening requests, potential-match handling, dispositions, monitoring and callback processing. | Veriff preferred; check/monitoring policy and provider proof pending. |
| Beneficial ownership and entity lookup | Not integrated. | Registry/entity matching, ownership import, source evidence and correction handling. | Deferred to future company/trust/family-office roadmap. |
| Document checklist and e-signature | Brades checklist, uploads, evidence review and replacement history implemented. Signature provider absent. | Provider envelopes, signer verification, callbacks, executed documents and certificates. Existing local acknowledgements are not provider-backed legal e-signatures. | Dropbox Sign API preferred sandbox candidate; legal/privacy/capability gates open. |

Position: the orchestration can be demonstrated through human review and internal engagement activation. Live KYC services are still outstanding.

## Module 2: Client servicing

### BUILD: Brades-owned capabilities

| Function | Current progress | Remaining development  Pilot disposition |
|---|---|---|---|
| Client self-service portal | Implemented for onboarding, documents and activities; responsive UI. | Ongoing service requests, profile-change requests and post-onboarding servicing. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |
| AI copilot for RM communications | Assistant foundation: authorised context, onboarding guidance and activity suggestions. | Approved knowledge/tone, communication drafting, source references, human approval and communication history. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |
| Meeting scheduling and preparation briefs | Appointment requests, acceptance, status changes and reminders implemented. | External calendars, availability and briefs assembled from authorised relationship information. | Outlook target confirmed; access/Teams proposals pending validation; no recording scope. |
| Relationship-aware alerts | Basic activity alerts implemented: overdue/due tasks, appointments and unread notifications. | Portfolio, servicing and governance signals; explainable relationship priorities. | Task/appointment/notification signals first; portfolio/governance signals deferred. |
| RM delegation and oversight engine | Partial: case ownership, review assignment and task delegation. | Client-book delegation, cover periods, handover, escalation and oversight. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |
| Service-quality and sentiment tracking | Not built. | Feedback, service measures, trends and reviewable relationship-risk signals. | Pilot target/foundation; detailed acceptance and implementation gaps remain. |

### API: third-party integration capabilities

| Function | Current progress | Remaining integration  Pilot disposition |
|---|---|---|---|
| Contact, household and entity data | External CRM absent; internal client/case records exist. | CRM connection, identity mapping, household relationships, field ownership, synchronisation and conflicts. | Individual pilot only; household/entity expansion deferred; CRM feasibility first. |
| Task and SLA workflow engine | Third-party workflow engine absent; internal basic tasks work. | Task/status mapping, SLA definitions, escalation events and duplicate prevention. | Dynamics/Dataverse first feasibility package; no implementation approved. |
| Portfolio data and performance feed | Not integrated in the current Brades application. | Accounts, holdings, transactions, valuations, performance and reconciliation. | Live feed deferred; labelled synthetic demonstrations only. |
| Client reporting and analytics | Reporting integration absent; basic dashboard summaries exist. | Reporting service, templates, authorised data delivery, generation and protected report access. | Operational reporting pilot scope; investment/performance integration deferred. |

Position: collaboration and portal foundations exist, but internal tasks/client records do not complete the required third-party CRM and SLA integrations.

## Module 3: Family-office management

### BUILD: Brades-owned capabilities

| Function | Current progress | Remaining development  Pilot disposition |
|---|---|---|---|
| Loan-note and intra-family lending tracker | Not built. | Parties, terms, interest, schedules, repayments, balances, evidence and reminders. | Deferred to future company/trust/family-office roadmap. |
| Gifting register | Not built. | Gifts, recipients, allowance rules, evidence and alerts. | Deferred to future company/trust/family-office roadmap. |
| Decision tracker and governance log | Audit foundation exists; governance workflow absent. | Councils/committees, proposals, decisions, resolutions, approvals and supporting evidence. | Deferred to future company/trust/family-office roadmap. |
| Trustee and beneficiary engagement portal | Participant and access foundations exist. | Dedicated views, restricted sharing, invitations, review and sign-off journeys. | Deferred to future company/trust/family-office roadmap. |
| Beneficiary education hub | Not built. | Curriculum, enrolment, engagement and completion tracking; generic LMS/content integration where required. | Deferred to future company/trust/family-office roadmap. |
| Family governance calendar | Appointment foundation exists. | Recurring governance cycles, obligations, agendas, deadlines and linked decisions. | Deferred to future company/trust/family-office roadmap. |

### API: third-party integration capabilities

| Function | Current progress | Remaining integration  Pilot disposition |
|---|---|---|---|
| Secure document vault | Azure Blob integrated for protected case-document storage. This is not a complete third-party document-management service. | Confirm service scope; family/entity access, classification, controlled sharing, retention and document-management connector as required. | Existing Blob-backed vault retained; separate DMS deferred; production gaps open. |
| Governance e-signature | Not integrated. | Reuse onboarding signature connector with governance-specific signers, documents and approvals. | Deferred to future company/trust/family-office roadmap. |
| Entity and structure mapping | No structure/registry service integrated; party records provide a starting point. | Entity links, ownership/effective dates, source references and authorised visual mapping. | Deferred to future company/trust/family-office roadmap. |
| Physical and passion-asset register | Not integrated. | Asset-provider connector, ownership, valuations, insurance/document links and synchronisation. | Deferred to future company/trust/family-office roadmap. |

Position: shared platform services can be reused, but specialised family-office functions remain mostly new development.

## Cross-module foundations already available

- FastAPI, PostgreSQL migrations, tenant isolation, guarded commands and role/case permissions.
- Client registration/invitations, six-role experience, configurable intake and submission controls.
- Private Blob content with PostgreSQL metadata and protected document access.
- Adviser review, corrections/resubmission, independent compliance decision and controlled internal activation.
- Audit/event records, tasks, appointments and durable in-app notifications.
- Role-aware assistant priorities; document extraction requires client review/confirmation. General assistant chat does not autonomously mutate business records.
- Azure staging and backend/frontend/browser regression coverage.

These foundations do not establish live KYC, legal e-signatures, external calendar delivery, CRM integration, portfolio reporting or production readiness.

## Consolidated development roadmap

This sequence supersedes the earlier all-modules expansion order for the initial pilot. It is dependency-based, not a funded implementation schedule. Documentation confirmation never means a connector is built.

| Order | Pilot work | Gate / status |
|---|---|---|
| 1 | Dynamics/Dataverse feasibility: written licensing, separate tenant-owned environment target, processing/support, minimum servicing task/SLA and acknowledgement model. | First priority confirmed. Required failed/unverified criteria block advancement. No provisioning or implementation approval. |
| 2 | Exact minimum CRM handoff/task maps, published client-task/review rules, policy and retention sign-off, cross-provider contracts. | Functional owners designated; named individuals, fields, targets and approvals pending. |
| 3 | Validate Veriff identity/screening, Dropbox Sign, Scaleway email, managed AI and Outlook/Teams against purpose-specific requirements. | Conditional candidates; synthetic fixtures only; no silent exceptions or substitutions. |
| 4 | After separate authorisation, implement bounded adapters, acknowledgement/reconciliation and decoupled approval-to-activation state changes with permission/regression tests. | Depends on relevant feasibility, contracts and specialist approvals. No current implementation authorisation. |
| 5 | Complete scoped individual-client servicing, operational reporting, delegation, client-visible tasks and confirmed assistant actions. | CRM owns servicing lifecycle/SLA; Brades owns evidence/onboarding; licensing and review/publication rules apply. |
| 6 | Production readiness and customer acceptance alongside each slice. | Retention, malware scanning, recovery, monitoring, audit and named release sign-off still outstanding. |
| Later | Corporate/trust/entity journeys, live portfolios/investment reporting, specialised family-office and physical assets. | Deferred scope, not deleted; each needs a separately agreed scenario/source/coverage. |

Detailed next work: [evaluation baseline and validation backlog](phase-1-evaluation-baseline.md), [Phase 1 plan](phase-1-integration-boundaries-and-data-ownership.md). No completion percentage is asserted without measured acceptance evidence.
