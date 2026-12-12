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
- **Reason:** Proves real PostgreSQL RLS enforcement without adding extra DB credentials in M1, keeps audit chain verification deterministic across sequence gaps, and blocks every mutation path (including `TRUNCATE`) at the database layer.
- **Alternatives rejected:** Testing RLS as superuser `proofrail`; error-raising `current_setting('app.org_id')` without `missing_ok`; requiring contiguous per-org `seq` numbers.
- **Consequences:** Every future migration adding a table with `org_id` must enable + force RLS (guarded by `test_all_org_id_tables_have_rls_enabled_and_forced`). M2 will add login credentials for `proofrail_app` when FastAPI endpoints query Postgres.
