# Intake document assistant — first version

Branch: `intake-assistant`, based on `develop` after merging `azure-deployment` (merge commit `4b48976`). No database migration is required: suggestions are transient and accepted answers use the existing guarded intake command.

## Client workflow

Open an editable intake → Help me fill this in → choose 1–5 files → agree to the named configured provider → Extract suggested answers → select/edit answers and resolve competing suggestions → Apply selected answers to form → complete remaining questions → Save Draft or Save and continue to Documents.

Nothing is selected automatically. Existing form answers are shown beside suggestions and require an explicit replacement selection. Extraction does not alter saved answers. The normal revision guard and pinned workflow schema validate the eventual draft save. Extraction suggestions and source files are not restored after navigation: apply and save before leaving.

## Configuration

Set `INTAKE_AI_ENABLED=true`, `AI_API_KEY`, `AI_MODEL` and an approved HTTPS `AI_BASE_URL`. The provider must support the existing OpenAI-compatible `/chat/completions` interface, JSON-object responses and PNG vision input. The existing read-only dashboard assistant's `AI_ENABLED` flag is independent. There is no heuristic fallback masquerading as AI.

Default: disabled. The UI identifies the configured provider host before the client agrees to transmit files. Choose a provider/region/retention policy approved for the data before enabling with real clients. Provider retention is governed by that provider's configuration; temporary application processing is not a claim of provider zero-retention. No live model calls are made by regression tests.

Azure staging deployment uses `apps.bicep` with `intakeAiEnabled=true`, `aiBaseUrl` and `aiModel`. The API reads `intake-ai-key` from private Key Vault through its managed identity; the frontend never receives the key. `publish-ai.bicep` provides a temporary manual private-network job to publish a securely supplied key; delete that job after success. Use ignored permission-600 parameter files, never password-bearing command arguments or image build contexts. The existing `.env` Cerebras key was validated with the available vision model `qwen-3.8-27b` using synthetic PDF/image data.

## Limits and processing

PDF/JPEG/PNG; 5 MB per file, 10 pages per PDF, 20 total pages. Body streams are bounded at 36 MB at both the Next proxy and API. Password-protected/invalid PDFs, unsupported images and excessive image dimensions are rejected. Images are decoded and re-encoded without original metadata; scanned PDF pages are rasterised. Text PDFs send bounded text. Raw uploads are not written to Blob, PostgreSQL or disk and do not become formal evidence. No remote URLs are accepted.

Synchronous bounded extraction runs in a FastAPI worker thread, with a 90-second provider timeout and no automatic retries. Cancellation stops the browser waiting; it may not cancel work already accepted by the provider. This first version has no durable background queue, malware-scanning service, model usage quotas or retained suggestion/provenance history. Such controls should precede broad production rollout.

## Permissions and validation

All endpoints require a session, active tenant and case-level `EDIT_INTAKE`; the upload additionally requires the CSRF header. Read-only cases and revoked or unrelated client access are rejected before model calls. Authorised assigned staff with existing edit permission can also use the feature; the assistant grants no new permissions. The pinned workflow schema restricts output fields/types/options. Investment objectives, booleans, consent, declarations and risk/preference fields are excluded. Invalid/unknown suggestions are discarded. Suggestions include a valid input-file/page reference and excerpt; text-PDF excerpts must occur in extracted text. Image OCR excerpts require client verification. Conflicting values remain separate choices.

The model cannot write records, verify KYC, approve evidence or submit/activate an engagement. Prompt instructions treat document content as untrusted. Model output is rendered as text and always reviewed. Private provider errors and credentials are not returned to the client.

## Verification

Regression coverage includes real PDF/image parsing, counts/sizes/page limits/encrypted PDFs, pinned schema validation, unsupported/ungrounded model output, vision request structure, real isolated PostgreSQL case permissions/tenant denial/revoked grants, CSRF, provider timeout, disabled mode, review-before-save, edited save/resume, revision conflicts and actual Next proxy stream limits. See the task completion message for final test totals.
