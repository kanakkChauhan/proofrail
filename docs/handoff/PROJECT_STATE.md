PROJECT_STATE (update at every checkpoint)
Date/time of last update: 2026-12-13 00:40 IST
Current milestone: M1 - Database and Domain Model   Status: in progress (Part A done + CI green; Part B written, not yet run)
Checkpoint reached (C1-C5): none
COMPLETED WORK
- M0: Repository skeleton (§23.2, 52 empty dirs with .gitkeep), Docker Compose stack (`postgres` pinned digest, `api`, `web`; MinIO removed per ADR-0002), `deploy/Dockerfile.api` and `deploy/Dockerfile.web`, GNU Make 3.81 `Makefile` (created via `printf '%b'`), minimal FastAPI `GET /healthz` + `pytest`, minimal Vite/React 18/strict TS frontend + `vitest`, `.pre-commit-config.yaml`, GitHub Actions CI (`ci.yml`), `README.md`, `ADR-0001`, `ADR-0002`, `DECISION_LOG.md` (`D-001`, `D-002`). Committed and pushed to `main`; CI green.
- M1 Part A: Config (`pydantic-settings`), async DB session, `db/locks.py` (D-004), `BaseRepository` (Python 3.12 generic syntax `class BaseRepository[ModelT: Base]`), 14 ORM models (§10.1–10.2), Alembic async setup + migration `0001_m1_part_a` (extensions `pgcrypto`, `pg_trgm`, `btree_gist`, `citext`; 14 tables; 8 seeded roles), `tests/db/test_part_a_constraints.py`, `Makefile` (`migrate`, `test-db`), CI `backend-db` Postgres service job, `D-003`, `D-004`. Verified locally, committed and pushed to `main`; GitHub Actions CI green (including `backend-db`).
- M1 Part B (files written, not yet run): 12 ORM models (§10.3–10.4), `BankChangeRequest.source_email_id` FK wired to `emails(id)`, migration `0002_m1_part_b` with `DEFERRABLE INITIALLY DEFERRED` circular FKs (`documents.current_version_id`, `invoices.current_version_id`), `tests/db/test_part_b_constraints.py`, `D-005`.
REPOSITORY STATE
- Branch: main                Last commit: M1 Part A pushed to main (CI green)
- Directory changes since the spec tree (additions or removals): added repo-root `.dockerignore` (small M0 addition); `docs/handoff/SPEC_v1.0.1.md` managed by owner
- Migrations applied (latest revision id): `0001_m1_part_a` applied (`0002_m1_part_b` written, not yet run)
- Services running locally: none (Postgres stopped after Part A verification)
IMPORTANT DECISIONS (ADR ids and one-line summaries)
- ADR-0001: State machines, not LangGraph
- ADR-0002: Remove MinIO from M0; choose local object storage in M2
- D-001: Rename CaseLedger -> Proofrail
- D-002: Remove MinIO from M0 per ADR-0002 (Option A)
- D-003: M1 Part A owner-chosen status CHECKs (`vendor_bank_accounts`, `vendor_verification_secrets`), `user_roles.org_id`, 8 seeded roles, deferred FKs for M1-B/M4/M8/M10-14, and `DEFERRABLE INITIALLY DEFERRED` circular FKs in M1-B
- D-004: `lock_in_order` uses `pg_advisory_xact_lock` (deviates from Spec §4.3 row-level `FOR UPDATE`/`FOR SHARE`; `FOR SHARE` cannot be expressed; M4/M6/M8 must revisit)
- D-005: M1 Part B owner-chosen CHECKs (`extraction_runs.status` terminal-only, `invoice_versions.reason`), `currency` default `'INR'` + `length=3`, nullable `invoice_versions.created_by`, and note on `extraction_runs.finished_at` nullability vs append-only
- Tooling & code notes:
  - Moved mypy `warn_redundant_casts` to global `[tool.mypy]` table (`app.domain` override keeps the remaining strict flags).
  - Added `[tool.ruff.lint.isort] known-third-party = ["alembic"]` to `backend/pyproject.toml`.
  - Rewrote `backend/app/db/repositories/base.py` using Python 3.12 generic syntax (`class BaseRepository[ModelT: Base]`).
  - Recreated `Makefile` with `printf '%b'` (adds `test-db`; `migrate` runs `alembic upgrade head`).
  - Gitleaks `v8.30.1` pinned manually (never run `pre-commit autoupdate`).
MODELS AND EXTERNAL SERVICES (verified dates)
- Model IDs pinned (models.yaml): none yet (M3+)
- LiveKit / STT / TTS / hosting choices and verified prices: none yet (M13+)
- M1 PyPI pins verified by owner (all released on or before 2026-11-28): `SQLAlchemy[asyncio]==2.0.55`, `asyncpg==0.32.0`, `alembic==1.20.1`, `pydantic-settings==2.16.3`, `pytest-asyncio==1.5.0`, `hypothesis==6.170.17`. M0 GitHub Actions / pre-commit / PyPI / npm pins unchanged.
TESTS
- Last full run: 2026-12-13 (M1 Part A)  Command: `make lint && make migrate && make test-db && make test` + GitHub Actions CI
- Passing: M1 Part A `ruff`, `mypy` (18 files), `eslint`, `tsc` clean; `alembic upgrade head` -> `0001_m1_part_a (head)`; `make test-db`: 9 passed against real Postgres; `make test`: backend 1 passed, frontend 1 passed; GitHub Actions CI green (including `backend-db`). (M1 Part B not yet run.)
- Failing: none
- Not yet written but required by the milestone: M1 Part C audit hash-chain, immutability triggers, RLS tests; M1 domain unit/property tests
EVALUATION RUNS (real only)
- none yet
KNOWN BUGS AND DEBT
- M0-DEBT-1: mypy note `"unused section app.domain"` until M1 adds files under `backend/app/domain/`. (severity: low; workaround: expected until M1 domain files)
- M0-DEBT-2: pytest deprecation warnings for `opentelemetry._logs` and Starlette `TestClient` with `httpx`. (severity: low; workaround: monitor on future upgrades)
- M0-DEBT-3: `/healthz` can reset the connection if hit within ~1 second of container start; no `api` Docker healthcheck yet. (severity: low; workaround: wait ~1s after `make up`)
- M0-DEBT-4: `pnpm 12.29.0` exists; staying on pinned `pnpm 12.24.0`. (severity: info; workaround: intentional pin)
- M1-DEBT-1 (D-004): `lock_in_order` uses advisory locks instead of §4.3 row-level `FOR UPDATE`/`FOR SHARE`; revisit in M4/M6/M8.
- M1-DEBT-2 (D-005): `extraction_runs.finished_at` is nullable per §10.3 despite `[append-only]` terminal-only status; revisit in M3.
- M1-DEFERRED-FKS (remaining — `bank_change_requests.source_email_id` wired in `0002_m1_part_b`):
  - `vendor_bank_accounts.fact_version_id -> fact_versions(id)` (add in M4)
  - `bank_change_requests.claim_fact_version_id -> fact_versions(id)` (add in M4)
  - `bank_change_requests.approval_id -> approvals(id)` (add in M8)
  - `bank_change_requests.verification_session_id -> verification_sessions(id)` (add in M10/M14)
OPEN QUESTIONS / ITEMS TO VERIFY
- Verify arm64 S3-compatible local storage image (SeaweedFS / RustFS / Garage) before M2
COSTS SO FAR
- API spend this month: $0.00   Budget caps set: no (no paid APIs in M0–M1)
NEXT EXACT TASK
- Run M1 Part B verification (`make lint`, `docker compose up -d postgres`, `make migrate`, `alembic current`, `make test-db`, `make test`, `make down`) and paste real output before starting M1 Part C.
RISKS TO WATCH
- 8 GB RAM on Apple M2: keep local Docker stack lean
- Never run `pre-commit autoupdate` blindly (can downgrade Gitleaks `v8.30.1`)
