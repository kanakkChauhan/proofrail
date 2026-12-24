# Decision Log

## D-001 (2026-12-12): Rename CaseLedger to Proofrail
- **Decision:** Rename the product from CaseLedger to Proofrail (specification v1.0.1, naming and branding only).
- **Reason:** Clearer positioning as the evidence and control layer for AI-powered business operations.
- **Alternatives rejected:** Keeping CaseLedger; publishing packages under the name `proofrail` to PyPI or npm.
- **Consequences:** All code, docs, comments, config, Docker images, and UI use `Proofrail` / `proofrail` (backend package remains `app`, pyproject name `proofrail-backend` with `Private :: Do Not Upload`, frontend `proofrail-web` with `"private": true`). Checks done: the `proofrail` package names on PyPI and npm are held by an unrelated project; GitHub handle, domain, and trademark were not verified. The old name appears only in this entry.

## D-002 (2026-12-12): Remove MinIO from M0; Defer Local Object Storage to M2 (ADR-0002)
- **Decision:** Remove `minio` from M0 `docker-compose.yml` and `.env.example` (Option A of ADR-0002); select local object storage at the start of M2.
- **Reason:** Local arm64 check confirmed `minio/minio:RELEASE.2025-02-28T09-55-16Z` is denied on Docker Hub; object storage is not needed until M2.
- **Alternatives rejected:** Unofficial MinIO mirrors/forks (supply-chain risk); adding an unverified S3 replacement in M0 before M2 requirements exist; local-disk-only storage without S3 parity.
- **Consequences:** M0 runs `postgres`, `api`, and `web` only. Before M2 begins, verify arm64 images for SeaweedFS/RustFS/Garage and introduce an `ObjectStore` interface.

## D-003 (2026-12-12): M1 Part A Status Enums, Tenancy Column, and Deferred/Circular FK Plan
- **Decision:**
  1. Set owner-chosen `CHECK` values where §10.2 omitted them: `vendor_bank_accounts.status IN ('active', 'superseded', 'revoked')` and `vendor_verification_secrets.status IN ('active', 'rotated', 'revoked')`.
  2. Add `org_id uuid NOT NULL -> organizations(id)` to `user_roles` for uniform tenant RLS; keep `roles`, `permissions`, and `role_permissions` as global static tables without RLS. Seed the 8 static `roles` keys in M1 Part A migration (do not seed `permissions` yet).
  3. Create forward-referenced UUID columns in M1 Part A without FK constraints (`vendor_bank_accounts.fact_version_id`, `bank_change_requests.claim_fact_version_id`, `bank_change_requests.verification_session_id`, `bank_change_requests.approval_id`, `bank_change_requests.source_email_id`) and add their FKs in the milestones/parts that create the target tables (`source_email_id` in M1 Part B; `fact_version_id` and `claim_fact_version_id` in M4; `approval_id` in M8; `verification_session_id` in M10/M14).
  4. Handle circular FKs in M1 Part B (`documents.current_version_id`, `invoices.current_version_id`) using `DEFERRABLE INITIALLY DEFERRED` foreign keys added in the same migration.
- **Reason:** Avoids stub tables for later milestones while preserving exact spec columns, nullability, and clean migration ordering.
- **Alternatives rejected:** Creating empty stub tables in M1 for M4/M8/M10; leaving circular references unconstrained.
- **Consequences:** Each deferred FK is tracked in migration comments and `PROJECT_STATE.md` so later milestones add the `FOREIGN KEY` constraints without forgetting.

## D-004 (2026-12-12): `lock_in_order` Uses Postgres Advisory Locks (Deviates from Spec §4.3)
- **Decision:** Implement `backend/app/db/locks.py:lock_in_order` using transaction-scoped Postgres advisory locks (`pg_advisory_xact_lock(hashtextextended(...))`) ordered by `organization -> vendor -> invoice -> bank_change -> approval -> payment_intent`.
- **Reason:** Works uniformly in M1 Part A before later-milestone tables (`invoices`, `approvals`, `payment_intents`) exist, while still preventing deadlocks via canonical lock ordering.
- **Alternatives rejected:** Row-level `SELECT ... FOR UPDATE` / `FOR SHARE` in M1 Part A (blocked until all 6 aggregate tables exist).
- **Consequences:** Deviates from Spec §4.3 (row-level `FOR UPDATE` / `FOR SHARE`). `FOR SHARE` (shared read-lock) semantics cannot be expressed with `pg_advisory_xact_lock`, and advisory locks do not coordinate with callers that only issue row-level `FOR UPDATE`. **M4, M6, and M8 must revisit this** and decide whether to migrate `lock_in_order` to row-level `FOR UPDATE` / `FOR SHARE` or formalize an ADR keeping advisory locks.

## D-005 (2026-12-13): M1 Part B Owner-Chosen Enums, Currency CHECK, and `invoice_versions.created_by` Nullability
- **Decision:**
  1. `extraction_runs.status` CHECK is restricted to terminal states `('succeeded', 'failed')` because `extraction_runs` is `[append-only]` (owner choice; not specified in §10.3). Note: §10.3 lists `extraction_runs.finished_at` as nullable, which conflicts with append-only terminal inserts; we keep `finished_at` nullable per §10.3 for now and flag the conflict for M3 extraction implementation.
  2. `invoice_versions.reason` CHECK is restricted to `('extraction', 'human_correction')` for now (owner choice; additional reasons can be added via a later migration if needed).
  3. `invoice_versions.created_by` is `uuid NULL -> users(id)` (owner deviation from §10.4, which marks it NOT NULL), because automated extraction runs have no human user. `documents.created_by` and `document_versions.uploaded_by` remain `NOT NULL -> users(id)` per spec.
  4. `purchase_orders.currency` and `invoice_versions.currency` are `text NOT NULL DEFAULT 'INR'` with `CHECK (length(currency) = 3)`.
- **Reason:** Aligns append-only constraints and automated extraction semantics without inventing non-human user rows or unverified enum values.
- **Alternatives rejected:** Allowing in-progress states (`running`) on an append-only table; creating synthetic system users for `invoice_versions.created_by`.
- **Consequences:** M3 extraction code must insert `extraction_runs` only upon completion (terminal status) and may leave `invoice_versions.created_by` NULL for automated runs.

## D-006 (2026-12-13): M1 Part C App Role, RLS Policy Semantics, Audit Hash Framing, and Immutability Triggers
- **Decision:**
  1. Create non-owner, non-superuser role `proofrail_app` idempotently (`NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) with `SELECT, INSERT` only on append-only tables (`extraction_runs`, `invoice_versions`, `invoice_lines`, `audit_events`) and DML on mutable tenant tables; M1 tests use `SET LOCAL ROLE proofrail_app` (promote to `LOGIN` + `APP_DATABASE_URL` when API routes begin in M2).
  2. Leave `organizations` (and global static tables `roles`, `permissions`, `role_permissions`) without RLS; enable and force RLS on all 23 tenant tables carrying `org_id`.
  3. Use fail-closed RLS policy `org_id = NULLIF(current_setting('app.org_id', true), '')::uuid` so unset `app.org_id` returns 0 rows on `SELECT` and rejects `INSERT`/`UPDATE`.
  4. `audit_events` uses `id uuid PK DEFAULT gen_random_uuid()`, global sequence `audit_events_seq_seq` (`nextval` fetched before hashing), `subject_id uuid NOT NULL` (use `org_id` with `subject_type = 'organization'` when an event has no narrower subject), `request_id text NOT NULL`, genesis `prev_hash = 32 zero bytes`, and `row_hash = SHA-256(b"proofrail-audit-v1" || prev_hash || canonical_json_utf8)` with UTC ISO-8601 microsecond `Z` timestamps set in Python.
  5. Enforce `BEFORE UPDATE OR DELETE` and `BEFORE TRUNCATE` immutability triggers on all 4 append-only tables.
  6. **Test note (`TRUNCATE`):** `test_truncate_is_blocked_by_trigger` runs on a separate engine connection (4 parametrized cases) rather than the shared `db_session` fixture, because PostgreSQL rejects `TRUNCATE` before firing the trigger whenever the current transaction has pending deferred FK / trigger events from earlier inserts in the same transaction (`cannot TRUNCATE ... because it has pending trigger events`).
- **Reason:** Proves real PostgreSQL RLS enforcement without adding extra DB credentials in M1, keeps audit chain verification deterministic across sequence gaps, and blocks every mutation path (including `TRUNCATE`) at the database layer.
- **Alternatives rejected:** Testing RLS as superuser `proofrail`; error-raising `current_setting('app.org_id')` without `missing_ok`; requiring contiguous per-org `seq` numbers.
- **Consequences:** Every future migration adding a table with `org_id` must enable + force RLS (guarded by `test_all_org_id_tables_have_rls_enabled_and_forced`). M2 will add login credentials for `proofrail_app` when FastAPI endpoints query Postgres.

## D-007 (2026-12-13): M1 Part D Pure Domain Layer Conventions, Deferred GSTIN Checksum, and Error Codes
- **Decision:**
  1. `errors.py`: Define `DomainError` (`code`, `message`, `details`) with 10 spec error codes (`VALIDATION_ERROR`, `STALE_EVIDENCE`, `POLICY_MISSING`, `POLICY_AMBIGUOUS`, `ILLEGAL_TRANSITION`, `IDEMPOTENCY_CONFLICT`, `VERSION_CONFLICT`, `FORBIDDEN`, `RATE_LIMITED`, `SENSITIVE_FIELD_USE_WORKFLOW`) plus `NOT_FOUND` (owner addition). Messages and `details` must never contain raw account numbers, PINs, or full sensitive identifiers—only lengths or reason codes.
  2. `money.py`: Integer paise (`amount_paise: int`, negatives allowed), `ROUND_HALF_UP` via `Decimal`, strict rejection of `bool` and `float`, 3-letter uppercase ASCII `currency` with mismatch raising `ValidationError`, and `format_inr(symbol=True)` using Indian 2-2-3 digit grouping.
  3. `indian_ids.py`:
     - **GSTIN (M1):** Structure only (15 chars, 2-digit state code, 10-char PAN block, entity char `[1-9A-Z]`, 14th char `'Z'`, 15th char `[0-9A-Z]`). State code set `01`–`38`, `97`, `99` is **UNVERIFIED** and must be verified in M3. The 15th-character **check-character algorithm is deferred to M3** per Spec §24 and must be verified from an authoritative GSTN source before implementation (never written from memory).
     - **PAN:** Format only `^[A-Z]{5}[0-9]{4}[A-Z]$` (no 4th-character restriction).
     - **IFSC:** `^[A-Z]{4}0[A-Z0-9]{6}$` after uppercasing.
     - **Bank account number:** ASCII digits only, configurable `min_len`/`max_len` defaulting to `9..18` (owner default; policy data will supply bounds in later milestones).
  4. Run `tests/property` alongside `tests/unit` in `make test` and the CI `backend` job.
- **Reason:** Keeps domain logic pure, strictly typed, and free of unverified checksum formulas while enforcing Security Principle #4 (no sensitive values in error payloads).
- **Alternatives rejected:** Writing the GSTIN check-character algorithm from memory; using floats for money; hardcoding bank account length bounds without parameters.
- **Consequences:** M3 must verify `UNVERIFIED_GST_STATE_CODES` and implement the verified GSTIN check-character algorithm before extraction/validation goes live.

## D-008 (2026-12-13): M2 Part A Infra, SeaweedFS 4.55 Config, `SecretStr`, and Approved Operational Defaults
- **Decision:**
  1. Pin SeaweedFS 4.55 to `chrislusf/seaweedfs@sha256:7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9` (`linux/arm64` confirmed, released 2026-11-23), bound only to `127.0.0.1:8333` with a 512 MB memory limit and read-only `deploy/seaweedfs/s3.json` (`Read`, `Write`, `List`, `Tagging`; no `Admin` for the app identity). Bind Postgres to `127.0.0.1:5432` only.
  2. Grant `proofrail_app` `LOGIN` exclusively via `deploy/postgres/init-app-role.sh` (Docker) and a CI step in `.github/workflows/ci.yml` using SQL-literal escaping (`format('%L')`), never via Alembic. Allowlist only `.env.example` and `deploy/seaweedfs/s3.json` in `.gitleaks.toml`.
  3. Add `deploy/Dockerfile.worker` and put `worker` under `profiles: ["worker"]` in `docker-compose.yml` until M2-C implements `app.workers.runner`.
  4. Wrap `app_database_url` and `s3_secret_key` in `SecretStr` in `backend/app/config.py`.
  5. Approved M2 operational defaults: max upload 20 MB, PDF/PNG/JPEG only, duplicate upload returns idempotent 200 (API behavior, not config), 30 pages (spec value; changed from 20 on 2026-12-13), 150 DPI, 25M pixels, 60 s sandbox timeout, session 8 h absolute / 30 min idle, `SameSite=Lax`, CSRF header `X-CSRF-Token`, job lease 60 s / heartbeat 20 s / 5 attempts, key template `orgs/{org_id}/raw/{sha256}`, bucket `proofrail-dev` (created in M2-D, no `-s3.autoCreateBucket`).
- **Reason:** Enforces least-privilege local/CI security boundaries, prevents unauthenticated S3 access, and keeps local Compose runnable before the worker module exists.
- **Alternatives rejected:** Running SeaweedFS without `-s3.config`; granting `Admin` to the app S3 identity; storing DB role passwords in Alembic migrations; exposing Postgres/SeaweedFS on `0.0.0.0`.
- **Consequences:** Existing local Postgres volumes require a one-time `ALTER ROLE` or `docker compose down -v`. Local check 2026-12-13: unauthenticated S3 request returned 403 and /status returned 200; `-s3.iam=false` remains UNVERIFIED.

## D-009 - M2 Part B: authentication, sessions, rate limiting (2026-12-13)

1. Session cookie `proofrail_session=<org_id>.<token>`: the server sets the tenant from org_id, then verifies sha256(token) against `sessions.token_hash` under normal RLS. No SECURITY DEFINER function. 8 h absolute, 30 min idle, HttpOnly, SameSite=Lax. CSRF token hashed in `sessions.csrf_hash`, header `X-CSRF-Token`, required on logout. Login is not CSRF-protected (no session yet).
2. New table `rate_limits` (migration 0004, ENABLE + FORCE RLS, tenant_isolation, GRANT to proofrail_app). Lockout per normalized email: 10 failures in a 900 s window locks for 900 s. bucket_key is a SHA-256 hex digest, never the raw email.
3. Login takes a row lock on the counter before verifying, so parallel guesses are serialized. Failed logins commit the counter and audit row, then raise; nothing queries after that commit because `set_tenant_context` is transaction-local. Locked attempts write no audit rows. Argon2 runs in a worker thread.
4. New error code `UNAUTHENTICATED` (HTTP 401) and `AuthenticationError`; the frozen code-set test now expects 12 codes.
5. `[tool.uv] exclude-newer = "2026-11-29T23:59:59Z"` enforces the 14-day rule on transitive packages. Locking it downgraded idna 3.22 -> 3.20 and opentelemetry-api 1.46.1 -> 1.45.2, which M0/M1 had let in too new. Bump the cutoff deliberately.
6. argon2-cffi 25.1.0, library defaults in production (argon2id, m=65536, t=3, p=4); tests inject cheap parameters.
7. Page limit 30 (spec value), replacing 20.

Debt: (a) no IP-scoped lockout; client IP behind a proxy is unreliable, so X-Forwarded-For trust is deferred; (b) stale `rate_limits` rows need a cleanup job; (c) unknown-org login attempts cost an Argon2 verify and cannot be rate-limited per org; (d) real-commit test rows persist (audit_events is append-only).

## D-010 - M2 Part C: job queue and worker (2026-12-14)

1. `jobs` table (migration 0005) per spec section 10.7, plus `org_id` with ENABLE + FORCE RLS and the tenant_isolation policy. The partial unique dedupe index is scoped per org: (org_id, kind, dedupe_key) while state is queued or running.
2. The only cross-org operation is `claim_next_job(worker, lease_seconds, kinds)`: SECURITY DEFINER, `search_path = pg_catalog, public`, EXECUTE revoked from PUBLIC and granted to proofrail_app only, returns (job_id, org_id, kind) only. FOR UPDATE SKIP LOCKED; expired leases are reclaimed; an expired lease with no attempts left marks the job dead. Verified locally where the owner is a superuser with BYPASSRLS; managed Postgres may not allow that (UNVERIFIED, check at M17).
3. Every write after a claim (heartbeat, complete, fail) is fenced on worker id, attempt number and state running, so a worker that lost its lease cannot overwrite the new owner. If a heartbeat fails the handler is cancelled and nothing is written.
4. Failure rows store only the exception class name; PermanentJobError messages (written by our own code) are stored and skip retries. Backoff is 5 s x 2^(attempts-1), capped at 3600 s, jittered to 50-100 percent; after max_attempts the job is dead (dead-letter).
5. Transactional outbox is deferred out of M2: enqueue is atomic with the caller's transaction because jobs live in the same database. The outbox returns with the first external side effect (ERP or payment calls). Deviation from the spec M2 listing.
6. A worker claims only kinds it has handlers for. Handlers register in app/workers/runner.py (empty until M2-D).
7. Config: job_heartbeat_seconds is now a float; new job_poll_interval_seconds (1.0).
8. Verified: killing a worker with SIGKILL mid-job leaves the job running until the lease expires, then another worker claims it as attempt 2 (spec M2 acceptance).

Debt: (a) the API and worker share the proofrail_app role, so API code could call claim_next_job (it returns ids only); a dedicated worker role comes later; (b) finished jobs (done/dead/failed) are never purged; (c) no metrics or queue-depth endpoint yet; (d) job runner tests commit real rows and clean up after themselves.


## D-011 - M2 Part D: document ingestion (2026-12-16)

1. PDF library: pypdfium2 5.15.2 (ADR-0003 updated), not PyMuPDF (spec); PyPI reports PyMuPDF as AGPL-3.0 or commercial. Word boxes are built from per-character boxes; the bundled PDFium licence is BSD-3-Clause (not legal advice).
2. Upload flow (POST /api/v1/documents, multipart file + doc_type + optional vendor_id; needs login, CSRF and permission document.upload): validate size and magic bytes, hash, store the original at a content-addressed key BEFORE the database transaction (no network call inside an open transaction), then in one transaction create document + version (received), enqueue document.ingest (dedupe_key = version id) and write an audit event. Identical bytes in the same org return 200 with the existing ids and job_id null; a race is caught by the unique (org_id, sha256) constraint.
3. Deviation from the spec: more than 30 pages is NOT a synchronous 422. The page count is known only after the sandbox runs (counting in the API process would run pdfium on untrusted bytes), so the version becomes rejected with reject_reason too_many_pages. 413 and 415 stay synchronous.
4. document_pages.text_words is a list of {text, box:[x0,y0,x1,y1]} in rendered pixels, origin top-left (points x dpi/72, y flipped against the crop box). SQL NULL means no text layer, [] means a text layer with no words (JSONB none_as_null). Words on rotated pages are dropped (a wrong evidence box is worse than none).
5. Sandbox: a child process with CPU, core, open-file and file-size rlimits (address-space limit on Linux only, macOS does not enforce it), a wall-clock kill of the whole process group, a scrubbed environment, page-count and rendered-pixel checks before rendering, and a parent that re-validates every manifest field. The limits that took effect are reported in the manifest. Network isolation is NOT enforced (needs container-level controls).
6. Ingestion handler: rejection marks the version rejected and completes the job (no retry); sandbox crash or timeout retries and on the final attempt rejects with sandbox_<reason>; writes are idempotent (deterministic page keys, locked version row, status re-check).
7. New error codes: PAYLOAD_TOO_LARGE (413), UNSUPPORTED_MEDIA_TYPE (415), DEPENDENCY_UNAVAILABLE (503); the frozen set is now 15 codes.
8. Verified 2026-12-16: curl upload returned 202, the Docker worker processed 2 pages with 6 words each, an identical re-upload returned 200; a SIGKILLed worker mid-ingest left the job running until the lease expired and a new worker finished it as attempt 2 (spec M2 acceptance).

Debt: (a) bodies without Content-Length are not limited by the app (the reverse proxy must enforce a limit), and FastAPI parses the multipart body before authentication; (b) no sandbox network isolation; (c) no words on rotated pages; (d) finished jobs, stale rate_limits rows and orphan blobs are never purged or swept; (e) S3 integration tests do not run in CI and real-commit tests leave rows in the dev database; (f) the dev bucket is created by a script, not by compose; (g) SeaweedFS -s3.iam=false is still UNVERIFIED; (h) the API and worker share the proofrail_app role.


## D-012 - M3: extraction and validation (2026-12-19)

1. The model only transcribes: every value is the text as printed or null; deterministic code parses amounts, dates and rates. Each value is anchored to page word boxes (anchored, ambiguous or unanchored); unanchored critical fields force review. Document text only goes in the user message.
2. Validation (pure): GSTIN structure and base-36 check character (27AAPFU0939F1ZV verified), IFSC, account format, dates, line arithmetic (1 paisa), totals (Rs 1), tax structure (CGST+SGST intra-state, IGST inter-state), currency. Tolerances are UNVERIFIED business assumptions; GST slab membership is NOT checked; the GST state-code set is still UNVERIFIED.
3. Risk tiers (decided without the spec card): BLOCK for duplicate, invalid bank details or inactive vendor; REVIEW for any other issue, unanchored critical field or ambiguous identifier anchor; AUTO otherwise (AUTO is not permission to pay).
4. Persistence: append-only extraction_runs with a redacted result (account number masked to last four), invoices with version 1 and lines. Missing amounts are stored as 0 (NOT NULL columns) and flagged by REVIEW. A failed extraction creates an invoice shell in EXTRACTION_REVIEW. Exact duplicates are stored with a '~DUP~' marker so the unique index holds. Invoice status is set directly until the M6 workflow engine.
5. Payee account number stored only as HMAC-SHA256 (dev default key), never logged.
6. Model calls are gated by a monthly per-tenant budget (USD 5 default) from the extraction_runs ledger; real calls off by default; concurrent calls may overshoot slightly. Model prices UNVERIFIED, default zero.
7. The rule-based gateway is the offline B1 baseline; the Gemini gateway, vision extraction and evaluation fixtures are M3-F.
8. Three-way matching rules (pure) exist but are not wired into the pipeline yet.

Debt: (a) no vision/OCR for scans; (b) unit prices beyond two decimals rounded to paise on storage; (c) unparseable line numbers stored as 0; (d) per-tenant budget; (e) no extraction fixtures or evaluation yet.


## D-013 - M3-F: Gemini gateway, vision, evaluation (2026-12-19)

1. No paid spend: the project uses the Gemini free tier or nothing. Real calls stay off by default and need three opt-ins (AI_REAL_CALLS_ENABLED, GEMINI_API_KEY, AI_ALLOW_PROVIDER_DATA_USE).
2. Google's pricing page says free-tier content may be used to improve its products. Therefore only synthetic data (the evaluation fixtures) may be sent on the free tier; real invoices never are. Production extraction of real documents stays on the text-layer pipeline with the rule-based extractor until a paid tier (content not used for training) is affordable.
3. Transport is REST over httpx (moved to main dependencies); no SDK. Errors carry reason codes only; the key is sent in a header and never logged.
4. Model IDs seen in the docs on 2026-12-19: gemini-3.5-flash, gemini-3.5-flash-lite, gemini-3.6-flash, gemini-3.7-flash, gemini-3.8-flash. I could not map prices or free-tier availability to a specific model from the page text, so prices stay 0 and UNVERIFIED; the model ID is configuration (default gemini-3.5-flash in the CLI). UNVERIFIED against the live API: the responseJsonSchema field name.
5. Vision extraction (pages with no text layer) transcribes images but every value is unanchored, so the risk rules force REVIEW. Wiring it into the document.extract job is pending.
6. Evaluation: 11 hand-labelled synthetic fixtures, offline baseline report in docs/evaluation. Metrics: tier accuracy, fixture pass rate, header field accuracy, unanchored rate, cost.


## D-014 - M4: evidence, claims, supersession (2026-12-20)

1. evidence is append-only (RLS plus copied append-only triggers; the app role has no UPDATE or DELETE): one row per extracted value with page, box and anchor status. Unanchored values are stored without a location and marked so.
2. claims reference their evidence (NOT NULL foreign key), so a claim without evidence cannot exist. They carry the invoice evidence_epoch they were written under.
3. Supersession: invalidate_claims bumps invoices.evidence_epoch and invalidates claims from earlier epochs. Decisions built on claims (M6 onward) must check claim status.
4. Vision extraction is wired into document.extract for scans, only with the real gateway and an object store; every vision value is unanchored so the invoice goes to REVIEW.
5. Debt: provenance is written in a second idempotent transaction after the invoice is stored, not the same transaction (re-running the job repairs a failure). Audit events for provenance are not written yet. Evidence is read from extraction_runs.result["fields"].

6. Gap vs spec: M4 was built from the schema and project rules; the fact_versions table and the two deferred foreign keys to it were not created. Reconcile before M10 (bank changes).


## D-015 - M6: guard wired into the worker (2026-12-21)

1. After claims are written, the extract job runs guard_run.guard_document_version in the same transaction: decide from claims and risk, move status only as invoice_workflow.next_status allows, update with an optimistic row_version check, and write an invoice.guarded audit event.
2. Idempotent: the same verdict, reasons, epoch and starting status are audited once, so job re-runs add nothing.
3. No new grant: proofrail_app already has table-wide UPDATE on invoices from M1. DEBT: narrow it to status and row_version (and any other columns the app updates) with column grants.
4. Tests assert no guard outcome reaches a payable status (matching is a later step).
5. Debt: no HTTP route to re-run the guard yet; the audit adapter matches append_audit_event parameters by name; fact_versions still open (see D-014).

## D-016 - M6 Batch 1: fact_versions, narrowed invoices grants, guard HTTP route (2026-12-22)

1. Migration `0006_m6_fact_versions` (`down_revision = "a8bfd103ade2"`) creates the append-only `fact_versions` table (`ENABLE + FORCE RLS`, `tenant_isolation`, `proofrail_block_append_only_mutation()` triggers for `UPDATE`/`DELETE`/`TRUNCATE`, `SELECT`/`INSERT` grants to `proofrail_app`) and wires the two deferred FKs from D-003/D-014 (`vendor_bank_accounts.fact_version_id` and `bank_change_requests.claim_fact_version_id`).
2. `proofrail_app` `UPDATE` on `public.invoices` is narrowed from table-wide to column-level (`vendor_id, po_id, status, current_version_id, row_version, evidence_epoch`) so immutable identity columns cannot be mutated by app code.
3. Added `POST /api/v1/invoices/{invoice_id}/guard` requiring `invoice.guard` permission and `X-CSRF-Token`, passing `actor_ref="user:<id>"` and `X-Request-ID` into `guard_run.guard_invoice`.
4. Rejected alternative: leaving `fact_versions` uncreated until M10 or keeping table-wide `UPDATE` on `invoices`. Reconciling both now closes the M1/M4 schema debt before matching and approvals.

## D-017 - M6 Closure: gated 3-way matching service and HTTP route (2026-12-22)

1. Extended `app/domain/matching.py` with `decide_match_status(issues, *, has_po, has_lines, risk_tier)`: returns `READY_FOR_PAYMENT` only when PO and lines exist, `three_way_issues` is empty, and `risk_tier == "AUTO"`; returns `EXTRACTION_REVIEW` for non-AUTO tiers (fail-closed) and `EXCEPTION` for any missing PO, empty lines, or line discrepancy.
2. Added `app/services/match_run.py` (`match_invoice`): runs only when `invoices.status == 'VALIDATING'` and an `invoice.guarded` audit event with `verdict = 'ADVANCE'` exists for the invoice's **current** `evidence_epoch` (otherwise raises `IllegalTransitionError`, HTTP 409). Uses optimistic `row_version` CAS and writes an idempotent `invoice.matched` audit event in the same transaction.
3. Added `POST /api/v1/invoices/{invoice_id}/match` requiring `invoice.match` permission and `X-CSRF-Token`.
4. Rejected alternative: allowing matching without verifying the `invoice.guarded` audit event for the current `evidence_epoch`, which would let stale or unguarded invoices bypass the provenance guard.

## D-018 - M5: Approval policy documents, Postgres FTS + pg_trgm retrieval, and policy claims (2026-12-22)

1. Migration `0007_m5_policies` (`down_revision = "0006_m6_fact_versions"`) creates `policy_documents` (versioned, partial unique index allowing one `active` version per `(org_id, code)`, `ENABLE + FORCE RLS`, `tenant_isolation`, `SELECT/INSERT/UPDATE` grants to `proofrail_app`) and append-only `policy_chunks` (generated `content_tsv` GIN FTS index, `pg_trgm` GIN trigram index on `content`, `ENABLE + FORCE RLS`, `proofrail_block_append_only_mutation()` triggers for `UPDATE`/`DELETE`/`TRUNCATE`, `SELECT/INSERT`-only grants).
2. Extended `evidence` with nullable `policy_chunk_id -> policy_chunks(id)` and `ck_evidence_source_consistent` so policy citations are stored as anchored `evidence` + `claims` rows (`field = "policy:<code>"`) bound to the invoice's `evidence_epoch`, without relaxing extraction anchoring rules (`page_no` + `box` still required when `policy_chunk_id IS NULL`).
3. Hybrid retrieval (`app/policy/retrieval.py`) combines Postgres `websearch_to_tsquery` + `ts_rank_cd` (0.65) with `pg_trgm` `GREATEST(similarity, word_similarity)` (0.35), requiring zero paid embeddings or external services.
4. Pure integer-paise approval tier resolution (`app/domain/policy_rules/limits.py`) fails closed with `PolicyMissingError` (0 tiers match) or `PolicyAmbiguousError` (>1 tiers match).
5. Rejected alternative: paid embedding APIs or storing policy rules only as unversioned JSON in `organizations.settings`, which would violate the zero-spend rule and lose citation provenance.

## D-019 - M7: Read/propose-only invoice investigation agent and offline fake gateway (2026-12-22)

1. Migration `0008_m7_agent` (`down_revision = "0007_m5_policies"`) creates `agent_runs` (`SELECT/INSERT/UPDATE`), append-only `agent_steps` (`SELECT/INSERT`-only + `proofrail_block_append_only_mutation()` triggers for `UPDATE`/`DELETE`/`TRUNCATE`), and `agent_proposals` (`SELECT/INSERT/UPDATE`, non-executing recommendations with `review_consistent` check). All three tables enforce `ENABLE + FORCE RLS` with `tenant_isolation`.
2. Pure domain rules (`app/domain/agent.py`) restrict tool calls to a closed read-only allowlist (forbidding `org_id`/`invoice_id`/`user_id` overrides) and deterministically verify that every cited claim ID is `valid`, `anchored`, and in the current `evidence_epoch`, and every policy ref came verbatim from `search_policy` (`recommend_ready_for_payment` requires at least one verified claim and one active policy citation). Unverified proposals are recorded with `status='blocked_ungrounded'`.
3. `app/agent/loop.py` holds zero DB session references; `app/services/agent_run.py` commits/closes every DB phase before awaiting `ModelGateway.generate_structured(...)` (honoring `app/ai/gateway.py`) and re-applies `set_tenant_context` on every phase.
4. `app/agent/fake_gateway.py` supplies a zero-spend offline `ModelGateway` conforming to `app/ai/gateway.py`. Human review (`POST /api/v1/agent/proposals/{id}/review`) fails closed on stale `evidence_epoch` and never bypasses `/guard` or `/match`.
5. Rejected alternative: giving the agent write tools (`approve_invoice`, bank update) or trusting LLM prose citations directly, which would bypass deterministic guard invariants.

## D-020 - M12-lite + M16-lite: Frontend AP review workbench and live observability (2026-12-22)

1. Added in-process `RequestMetrics` + pure ASGI `RequestObservabilityMiddleware` (`backend/app/observability.py`) propagating `X-Request-Id`, normalizing UUID route segments, recording status/latency percentiles, and emitting structured JSON logs without ever logging request/response bodies or credentials.
2. Added `GET /readyz` (PostgreSQL `SELECT 1` readiness probe), `GET /api/v1/ops/summary` (tenant-scoped invoice/agent/proposal counts, active policy count, total AI micro-USD spend, live `verify_audit_chain` check, HTTP telemetry), `GET /api/v1/ops/audit` (append-only audit timeline), and `GET /api/v1/invoices/{id}/claims` (claims + evidence anchors + `evidence_epoch`).
3. Built the React 18 + TypeScript AP Review Workbench (`frontend/src/`) with zero new npm dependencies: Vite dev proxy via `loadEnv`, integer-paise INR formatting without float drift, CSRF-protected API client (`credentials: "include"`, in-memory `X-CSRF-Token`), live observability strip, filterable invoice queue, anchored claims viewer, policy search, audit timeline, and human proposal review controls.
4. Rejected alternative: adding heavy SPA routers/state libraries or external paid APM/telemetry SDKs (violates zero-spend and minimal-surface principles).

## D-021 - M8: Real approvals, SoD, epoch gating, and deferred FK (2026-12-22)

1. Added `approvals` and append-only `approval_decisions` tables (RLS, grants, triggers) and wired the deferred `bank_change_requests.approval_id` FK in `0009_m8_approvals`.
2. Debt note: `/api/v1/ops/audit` needs a dedicated `audit.read` permission; `scripts/seed_dev.py` holds both `clerk` and `org_admin` roles for local convenience only.

## D-022 - M10 part 1: Bank-change verification sessions and deferred FK (2026-12-22)

Added `verification_sessions` (RLS, grants), wired the deferred `bank_change_requests.verification_session_id` FK in `0010_m9_bank_change_verification`, and added verification + maker-checker apply service/routes.

## D-023 - M9: Simulated ERP, payment instructions, reconciliation, and audit.read (2026-12-23)

1. Added `payment_instructions` and append-only `payment_status_history` (RLS, grants, triggers) in `0011_m9_payments` with dedicated `payment.create`, `payment.read`, `payment.reconcile`, and `audit.read` (`org_admin`-only) permissions.
2. Added deterministic in-process `SimulatedErpClient` (`app/erp/simulated.py`) with test-only fault injection disabled by default and unreachable from HTTP. Payment submission commits `SENT` in Transaction 1 before calling ERP, then settles `CONFIRMED`/`FAILED` + invoice state + audit in Transaction 2.
3. Cleared `audit.read` debt on `/api/v1/ops/audit`. Remaining open debt: dev seed dual roles (`clerk` + `org_admin`) and voice verification simulator-only channel (M10 part 1).

## D-024 - M10 part 2: Bank-change pre-registered contacts, account activation, dedicated RBAC, and UI (2026-12-23)

1. Added migration `0012_m10_bank_change_permissions` granting dedicated `bank_change.read/create/verify/apply/reject` permissions to `org_admin`.
2. Enforced active pre-registered `vendor_contacts` matching the channel in `start_verification_session`, attempt-budget retries before `VERIFICATION_FAILED`, keyed HMAC-SHA256 (`payee_hmac_key`), and atomic trusted `vendor_bank_accounts` supersession + activation + `fact_versions` (`verified`) on `APPLIED`.
3. Added `POST /api/v1/bank-changes/{id}/reject` and frontend `BankChangePanel` + Vitest.

## D-025 - Control hardening across approvals, bank changes, crypto, and payments (2026-12-23)

1. Approvals gated on `READY_FOR_PAYMENT` (request moves invoice to `AWAITING_APPROVAL` and bumps `row_version`); `decide_approval` re-checks `AWAITING_APPROVAL` and `evidence_epoch` under the invoice row lock.
2. Explicit role hierarchy `approver < controller < finance_director` (`org_admin` does NOT implicitly outrank); active `approval_limits` row required for every human approval (fail-closed when missing, and `grand_total_paise <= limit_paise` for invoices); `min_approvals` counts distinct approvers.
3. `verify/start` omits `challenge_code` unless `dev_expose_challenge_code=True` (default `False`); confirming user must differ from requester.
4. Migration `0013_d025_approval_binding` adds `subject_type`/`subject_id`/`consumed_at` to `approvals` and binds bank-change approvals (`required_role='controller'`, requester cannot decide, atomic consumption on apply).
5. AES-256-GCM encryption (`cryptography==50.0.2`, released 2026-09-30) via `account_enc_key` (32-byte base64, required outside dev/test); decrypted only inside `SimulatedErpClient`.
6. Payment hardening: active vendor check, `SENT`-retry open-BCR and cooling-off re-checks, `payee_mismatch` check against vendor master, nested-savepoint `IntegrityError` idempotency re-read, stored `erp_reference` verification in reconcile, and `invoices.row_version` bumps.

## D-026 - M11: Tamper-evident AP provenance ledger & evidence packs (2026-12-24)

1. Added migration `0014_m11_evidence_ledger` creating append-only `public.evidence_packs` (RLS `tenant_isolation`, `UPDATE`/`DELETE`/`TRUNCATE` immutability triggers, `SELECT`/`INSERT`-only grants to `proofrail_app`) and dedicated `ledger.read` / `ledger.export` permissions for `org_admin`.
2. Implemented pure canonical SHA-256 sealing and offline verifier (`app/ledger/pack.py`) blocking forbidden secret/ciphertext fields (`account_enc`, `challenge_code_hash`, etc.).
3. `POST /api/v1/ledger/invoices/{id}/seal` verifies the live tenant audit hash chain fail-closed before sealing and appends `ledger.evidence_pack_sealed` to `audit_events`.
4. Added `LedgerPanel` UI + Vitest test wired into `api.ts` and `App.tsx`.

## D-027 - M12: Vendor & pre-registered contact master and worker maintenance jobs (2026-12-24)

1. Added migration `0015_m12_vendor_perms` granting dedicated `vendor.read`, `vendor.manage`, and `jobs.enqueue` permissions to `org_admin`.
2. Added pure vendor/contact validation (`app/domain/vendors.py`), transactional service (`app/services/vendors.py`), and CSRF/RBAC routes (`app/api/v1/vendors.py`): manages vendor status (`active`/`on_hold`/`blocked`), pre-registered contacts (`active`/`frozen`/terminal `superseded`), bumps `row_version` + `evidence_epoch`, logs audit events, and returns only masked bank accounts (`last4` + `ifsc`).
3. Added background worker handlers (`app/workers/jobs/maintenance.py`) for `payment.reconcile` and `ledger.seal_pack`, registered in `app/workers/runner.py` and enqueueable via `/api/v1/ops/jobs/*`.
4. Added frontend `VendorMasterPanel` + Vitest test wired into `api.ts` and `App.tsx`.
