# Proofrail Project State

- **Date of last update:** 2026-12-24
- **Current milestone:** M12 — Vendor & Pre-Registered Contact Master + Background Maintenance Worker Jobs (`D-027`) — all local gates green; committing and verifying CI on `main`
- **Checkpoint reached (C1-C5):** none (C1 not yet reached)

## Completed Work (M0–M12 + D-025)
- **M0:** Repository skeleton, Docker Compose stack (`postgres` pinned digest, `api`, `web`; MinIO removed per ADR-0002), Dockerfiles, `Makefile`, FastAPI `/healthz`, Vite/React 18/strict TS frontend + Vitest, `.pre-commit-config.yaml`, GitHub Actions CI, `ADR-0001`, `ADR-0002`, `D-001`, `D-002`.
- **M1 (Parts A–E):** Config, async DB session, `db/locks.py` (`D-004`), `BaseRepository`, ORM models, Alembic migrations `0001`–`0003` (`audit_events` hash chain, immutability triggers, `proofrail_app` grants, `ENABLE`+`FORCE` RLS on tenant tables), pure domain layer (`errors`, `money`, `indian_ids`), Hypothesis property tests, `D-003`–`D-007`.
- **M2:** SeaweedFS 4.55 object storage (`ADR-0003`), auth & sessions, rate limits, jobs queue & worker, sandboxed PDF rasterise (`pypdfium2==5.15.2`), upload/ingestion, dev seed (`make seed`), `D-008`–`D-011`.
- **M3:** Extraction pipeline (anchoring, validation, risk tiers, matching rules), rule-based baseline, Gemini REST gateway (off by default, free tier only), vision extraction, 11 labelled synthetic fixtures + offline eval (`D-012`, `D-013`).
- **M4:** Append-only `evidence` and `claims` tables with RLS, provenance service, epoch-based claim invalidation, vision wired into `document.extract` (`D-014`).
- **M5:** Policy documents, chunking, full-text search, and policy-check claim generation (`D-018`).
- **M6:** `fact_versions` table & grants, guard rules/HTTP endpoints, 3-way matching engine (`D-017`).
- **M7:** Investigation agent loop, step logging, proposals, and human review workflow (`D-019`).
- **M12-lite + M16-lite:** `ReviewWorkbench` UI and `/api/v1/ops/summary` (`D-020`).
- **M8:** Approvals & append-only `approval_decisions`, migration `0009_m8_approvals`, SoD & epoch gating, `ApprovalsPanel` UI (`D-021`, `d48a04f`).
- **M10 part 1:** `verification_sessions`, bank-change request & verification routes, migration `0010_m9_bank_change_verification` (`D-022`, `a28f469`).
- **M9:** Deterministic `SimulatedErpClient`, `payment_instructions`, append-only `payment_status_history`, two-phase ERP I/O + reconciliation, dedicated `audit.read` RBAC, `PaymentPanel` UI, migration `0011_m9_payments` (`D-023`, `62d0147`).
- **M10 part 2:** Active pre-registered `vendor_contacts` enforcement, retryable verification attempt budget, keyed HMAC-SHA256 (`payee_hmac_key`), atomic trusted `vendor_bank_accounts` supersession + activation + `verified` `fact_versions`, dedicated `bank_change.*` RBAC, `BankChangePanel` UI, migration `0012_m10_bank_change_permissions` (`D-024`, `1ac3414`).
- **D-025 Control Hardening (`1ea687f`, CI green):**
  - Invoice approvals gated on `READY_FOR_PAYMENT` (moves to `AWAITING_APPROVAL`, bumps `row_version`), explicit role rank (`approver < controller < finance_director`, no implicit `org_admin` bypass), fail-closed active `approval_limits`, distinct-approver quorum.
  - `verify/start` omits `challenge_code` unless `dev_expose_challenge_code=True` (default `False`); confirming user must differ from requester.
  - Migration `0013_d025_approval_binding` binds `approvals` via `subject_type`/`subject_id`/`consumed_at` with controller-tier bank-change approvals consumed atomically on apply.
  - AES-256-GCM encryption (`cryptography==50.0.2`, uploaded `2026-09-30`, via `account_enc_key`, required outside `dev`/`test`), decrypted strictly inside `SimulatedErpClient.submit_payment`.
  - Payment hardening: active vendor check, `SENT`-retry open-BCR and cooling-off re-checks, `payee_mismatch`, canonical lock ordering (`invoices` -> `payment_instructions`) + idempotent Tx2 settlement + nested-savepoint `IntegrityError` re-read, stored `erp_reference` reconciliation, and `invoices.row_version` bumps.
  - `BankChangePanel` verify-confirm and approval-picker apply controls + Vitest.
- **M11 Provenance Ledger & Verifiable Evidence Packs (`D-026`, `b780bbd`, CI green):**
  - Migration `0014_m11_evidence_ledger` creates append-only `public.evidence_packs` (`ENABLE`+`FORCE` RLS `tenant_isolation`, `UPDATE`/`DELETE`/`TRUNCATE` immutability triggers, `SELECT`/`INSERT`-only grants to `proofrail_app`) and dedicated `ledger.read` / `ledger.export` permissions for `org_admin`.
  - Pure canonical SHA-256 sealing & offline verifier (`app/ledger/pack.py`), transactional ledger service & CSRF/RBAC routes (`app/services/ledger.py`, `app/api/v1/ledger.py`), and frontend `LedgerPanel` + Vitest.
- **M12 Vendor Master, Pre-Registered Contacts & Worker Maintenance Jobs (`D-027`):**
  - Migration `0015_m12_vendor_perms` grants dedicated `vendor.read`, `vendor.manage`, and `jobs.enqueue` permissions to `org_admin`.
  - Pure domain validation (`app/domain/vendors.py`), transactional service (`app/services/vendors.py`), and CSRF/RBAC routes (`app/api/v1/vendors.py`, wired in `app/main.py`): vendor lifecycle (`active` / `on_hold` / `blocked`) bumping `row_version` + `evidence_epoch`, pre-registered contact management (`active` / `frozen` / terminal `superseded`), masked bank account summaries (`last4` + `ifsc` only), and full audit-chain logging.
  - Background worker handlers (`app/workers/jobs/maintenance.py`) for `payment.reconcile` and `ledger.seal_pack`, registered in `app/workers/runner.py` and enqueueable via `/api/v1/ops/jobs/*`.
  - Frontend `VendorMasterPanel` + Vitest (`VendorMasterPanel.test.tsx`) wired into `api.ts` and `App.tsx`; `scripts/seed_dev.py` updated with `vendor.read`, `vendor.manage`, and `jobs.enqueue`.

## Repository State
- **Branch:** `main` (building on CI-green `b780bbd`)
- **Latest Alembic revision:** `0015_m12_vendor_perms` (`downgrade -1` to `0014_m11_evidence_ledger` and re-`upgrade head` verified against real Postgres)
- **Key verified pins:** `cryptography==50.0.2` (uploaded `2026-09-30`, satisfies both >=14-day cooldown and `[tool.uv] exclude-newer = "2026-11-29T23:59:59Z"`), `SQLAlchemy[asyncio]==2.0.55`, `alembic==1.20.1`, `fastapi==0.165.0`, `pypdfium2==5.15.2`, `pnpm 12.24.0`, SeaweedFS `4.55`.

## Verified Test Counts (Real Local Output — 2026-12-24)
- `make lint`: Ruff clean; Mypy clean (`203 source files`); ESLint + TypeScript (`tsc --noEmit`) clean.
- `make test`:
  - Backend unit + Hypothesis property: **`444 passed, 1 skipped`** (445 collected, `9.67s`).
  - Frontend Vitest: **`9 passed`** across **`8`** test files (`426ms`).
- `pnpm run build`: Vite production bundle clean (`dist/assets/index-C26rdjii.js`, `179.98 kB`, `74ms`).
- `make test-db`: **`138 passed`** in `20.10s` against real Postgres with `proofrail_app` RLS.
- `pre-commit run --all-files`: `ruff check`, `ruff format`, and `Detect hardcoded secrets` all `Passed`.

## Known Bugs & Open Debt
- **DEV-SEED-DEBT:** `scripts/seed_dev.py` grants dual roles (`clerk` + `org_admin`) to local convenience users (dev-only).
- **VOICE-SIM-DEBT:** Out-of-band voice verification channel is simulator-only (LiveKit / STT / TTS deferred to M13+).
- **M0-DEBT-2:** Starlette `TestClient` / `httpx` deprecation warning in backend unit test output.
- **M0-DEBT-3:** No Docker `api` healthcheck yet (~1s startup window after `make up`).
- **M0-DEBT-4:** Intentional `pnpm 12.24.0` pin.
- **M1-DEBT-1 (D-004):** `lock_in_order` uses advisory locks; approval and payment hot paths use explicit row-level `FOR UPDATE` in canonical lock order (`invoices` -> `payment_instructions`).
- **M1-DEBT-2 (D-005):** `extraction_runs.finished_at` remains nullable.
- **M1-DEBT-3 (Part C):** Future migrations adding tables must explicitly `GRANT` to `proofrail_app`.

## Costs & Risks
- **API spend:** $0.00 (no paid live APIs invoked).
- **Risks:** Keep Docker stack lean on 8 GB RAM M2; never run `pre-commit autoupdate` blindly (keep Gitleaks `v8.30.1` pin).

## Next Exact Task
- Confirm GitHub Actions CI is green on `main` for the M12 commit, then proceed to M13 (workflow orchestration / offline evaluation verifiers / voice-channel readiness).
