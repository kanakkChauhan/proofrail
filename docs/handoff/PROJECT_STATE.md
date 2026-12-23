PROJECT_STATE (update at every checkpoint)
Date/time of last update: 2026-12-20
Current milestone: M10 part 2 - Bank-Change Activation & UI (D-024)   Status: M8 (D-021), M9 (D-023), M10 part 1 (D-022) done; M10 part 2 built locally
Checkpoint reached (C1-C5): none (C1 not yet reached)
COMPLETED WORK
- M0: Repository skeleton (§23.2, 52 empty dirs with .gitkeep), Docker Compose stack (`postgres` pinned digest, `api`, `web`; MinIO removed per ADR-0002), `deploy/Dockerfile.api` and `deploy/Dockerfile.web`, GNU Make 3.81 `Makefile` (created via `printf '%b'`), minimal FastAPI `GET /healthz` + `pytest`, minimal Vite/React 18/strict TS frontend + `vitest`, `.pre-commit-config.yaml`, GitHub Actions CI (`ci.yml`), `README.md`, `ADR-0001`, `ADR-0002`, `DECISION_LOG.md` (`D-001`, `D-002`). Committed and pushed to `main`; CI green.
- M1 Part A: Config (`pydantic-settings`), async DB session, `db/locks.py` (D-004), `BaseRepository` (`class BaseRepository[ModelT: Base]`), 14 ORM models (§10.1–10.2), Alembic async setup + migration `0001_m1_part_a` (`pgcrypto`, `pg_trgm`, `btree_gist`, `citext`; 14 tables; 8 seeded roles), `tests/db/test_part_a_constraints.py`, `Makefile` (`migrate`, `test-db`), CI `backend-db` Postgres job, `D-003`, `D-004`. CI green.
- M1 Part B: 12 ORM models (§10.3–10.4), `BankChangeRequest.source_email_id` FK wired to `emails(id)`, migration `0002_m1_part_b` with `DEFERRABLE INITIALLY DEFERRED` circular FKs (`documents.current_version_id`, `invoices.current_version_id`), `tests/db/test_part_b_constraints.py`, `D-005`. CI green (`b39051d`).
- M1 Part C: `AuditEvent` model (§10.10), `db/audit.py` (per-org advisory lock, explicit `nextval`, SHA-256 hash chain + verifier), `set_tenant_context` in `db/session.py`, migration `0003_m1_part_c` (`audit_events`, `UPDATE`/`DELETE`/`TRUNCATE` immutability triggers on 4 append-only tables, `proofrail_app` NOLOGIN role + grants, `ENABLE`+`FORCE` RLS on all 23 `org_id` tables), `tests/db/test_part_c_audit_rls_triggers.py`, `D-006`. CI green (`55a7c85`).
- M1 Part D1: Pure domain layer (`app/domain/__init__.py`, `errors.py`, `money.py`, `indian_ids.py`), unit tests (`test_domain_errors.py`, `test_domain_money.py`, `test_domain_indian_ids.py`), Hypothesis property tests (`tests/property/test_domain_properties.py`), `D-007`, `Makefile` and `ci.yml` updated to run `tests/property`.
- M1 Part E: `tests/db/test_part_e_hardening.py` (audit append/verify and cross-tenant block under `proofrail_app`, `tenant_isolation` policy check across all `org_id` tables) and verified `alembic downgrade 0002_m1_part_b` -> `alembic upgrade head` -> `0003_m1_part_c (head)` against real Postgres.
- M2 Part A (verified locally 2026-12-13): deploy/postgres/init-app-role.sh, deploy/seaweedfs/s3.json, .gitleaks.toml, deploy/Dockerfile.worker, docker-compose.yml (seaweedfs; worker under profiles; 127.0.0.1 binds), config.py (SecretStr + M2 defaults), test_config.py, ci.yml proofrail_app LOGIN step, .env.example, ADR-0003, D-008.
- M2 done (D-009, D-010, D-011): auth and sessions, rate limits, jobs queue and worker, object store, sandboxed rasterise, upload and ingestion, dev seed (make seed). Backend: 168 unit tests, 89 DB tests.
- M3 done (D-012, D-013): extraction pipeline (anchoring, validation, risk tiers, matching rules), rule-based baseline, Gemini REST gateway (real calls off by default, free tier only), vision extraction, 11 labelled synthetic fixtures with an offline evaluation. Commits 0262815, 90455ff.
- M4 done (D-014): evidence (append-only) and claims tables with RLS, provenance service, claim invalidation by evidence epoch, vision wired into document.extract for scans. Commits cdcf441, a50c430. GAP: fact_versions was not created (see deferred FKs).

REPOSITORY STATE
- Branch: main                Last commit: `a50c430` (origin/main synced)
- Directory changes since the spec tree (additions or removals): added repo-root `.dockerignore` (small M0 addition); `docs/handoff/SPEC_v1.0.1.md` managed by owner
- Migrations applied (latest revision id): `a8bfd103ade2` (head; M4 evidence and claims) (older note: 0003 downgrade to `0002_m1_part_b` and re-upgrade to `0003_m1_part_c` verified)
- Services running locally: none (`make down` clean)
IMPORTANT DECISIONS (ADR ids and one-line summaries)
- ADR-0001: State machines, not LangGraph
- ADR-0002: Remove MinIO from M0; choose local object storage in M2
- D-001: Product rename to Proofrail (see DECISION_LOG.md D-001)
- D-002: Remove MinIO from M0 per ADR-0002 (Option A)
- D-003: M1 Part A owner-chosen status CHECKs, `user_roles.org_id`, 8 seeded roles, deferred FKs, and `DEFERRABLE INITIALLY DEFERRED` circular FKs
- D-004: `lock_in_order` uses `pg_advisory_xact_lock` (deviates from §4.3 row-level `FOR UPDATE`/`FOR SHARE`; revisit in M4/M6/M8)
- D-005: M1 Part B owner-chosen CHECKs, `currency` default `'INR'` + `length=3`, nullable `invoice_versions.created_by`, and `extraction_runs.finished_at` note
- D-006: M1 Part C `proofrail_app` NOLOGIN role (`SET LOCAL ROLE` in tests), no RLS on `organizations`, fail-closed RLS on 23 tenant tables, `audit_events` hash framing, `UPDATE`/`DELETE`/`TRUNCATE` triggers, and separate-connection `TRUNCATE` test
- D-007: M1 Part D pure domain layer (`errors.py`, `money.py`, `indian_ids.py`); GSTIN structure-only in M1 (`UNVERIFIED_GST_STATE_CODES` and check-character algorithm deferred to M3); `tests/property` in `make test` and CI
- ADR-0003: SeaweedFS 4.55 object storage; PDF library decision PROPOSED (pypdfium2 vs PyMuPDF, licences unverified); upload-first SHA-256 keys; proofrail_app LOGIN outside Alembic.
- D-008: M2 Part A infra, SeaweedFS s3.json non-Admin identity, 127.0.0.1-only binds, SecretStr config, approved M2 operational defaults.
- Tooling notes: global mypy `warn_redundant_casts`, `[tool.ruff.lint.isort] known-third-party = ["alembic"]`, Python 3.12 generic syntax in `BaseRepository`, `Makefile` built via `printf '%b'`, Gitleaks `v8.30.1` pinned manually (never run `pre-commit autoupdate`).
MODELS AND EXTERNAL SERVICES (verified dates)
- Model IDs are configuration (AI_EXTRACTION_MODEL_ID); eval CLI default gemini-3.5-flash; prices UNVERIFIED and set to 0; free tier only; Gemini REST field names UNVERIFIED against the live API
- LiveKit / STT / TTS / hosting choices and verified prices: none yet (M13+)
- SeaweedFS 4.55: chrislusf/seaweedfs@sha256:7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9 (linux/arm64 verified by owner; GitHub release published 2026-11-23). Local check: no-auth S3 request returned 403, /status returned 200.
- M1 PyPI pins verified by owner (released on or before 2026-11-28): `SQLAlchemy[asyncio]==2.0.55`, `asyncpg==0.32.0`, `alembic==1.20.1`, `pydantic-settings==2.16.3`, `pytest-asyncio==1.5.0`, `hypothesis==6.170.17`. M0 GitHub Actions / pre-commit / PyPI / npm pins unchanged.
TESTS
- Last full run: 2026-12-13  Command: `make lint && make test && make test-db` + `alembic downgrade 0002_m1_part_b && alembic upgrade head && make test-db`
- Passing (real local output): `ruff` clean; `mypy` 34 source files clean; `eslint` + `tsc` clean; `make test`: backend 23 passed (unit + Hypothesis property), frontend 1 passed; `make test-db`: 26 passed (both before and after `0003` downgrade/re-upgrade).
- M2-A local run 2026-12-13: ruff + mypy (35 files) clean; backend 25 passed; frontend 1 passed; test-db 26 passed; pre-commit gitleaks passed. GitHub CI not yet confirmed.
- 2026-12-20: ruff and mypy clean (128 files); unit and property 378 passed, 1 skipped; frontend 1 passed; test-db 102 passed; CI green on 90455ff
- Failing: none
- CI status: Parts A–E green.
- Not yet written but required by the milestone: none for M1
EVALUATION RUNS (real only)
- 2026-12-19: rule-based baseline, 11 synthetic fixtures: 100% tier accuracy, 100% header field accuracy, 0% unanchored (docs/evaluation/extraction-rule_based.md). Gemini run: not run (no key).
KNOWN BUGS AND DEBT
- M0-DEBT-2: pytest deprecation warnings for `opentelemetry._logs` and Starlette `TestClient` with `httpx`. (severity: low; workaround: monitor on future upgrades)
- M0-DEBT-3: `/healthz` can reset the connection if hit within ~1 second of container start; no `api` Docker healthcheck yet. (severity: low; workaround: wait ~1s after `make up`)
- M0-DEBT-4: `pnpm 12.29.0` exists; staying on pinned `pnpm 12.24.0`. (severity: info; workaround: intentional pin)
- M1-DEBT-1 (D-004): `lock_in_order` uses advisory locks instead of §4.3 row-level `FOR UPDATE`/`FOR SHARE`; revisit in M4/M6/M8.
- M1-DEBT-2 (D-005): `extraction_runs.finished_at` is nullable per §10.3 despite `[append-only]` terminal-only status; revisit in M3.
- M1-DEBT-3 (Part C): future migrations adding tables must explicitly `GRANT` to `proofrail_app` (no `ALTER DEFAULT PRIVILEGES`).
- M1-DEFERRED-FKS (remaining):
  - `vendor_bank_accounts.fact_version_id -> fact_versions(id)` (NOT done in M4: no fact_versions table yet; reconcile with the spec's M4 section)
  - `bank_change_requests.claim_fact_version_id -> fact_versions(id)` (NOT done in M4: no fact_versions table yet; reconcile with the spec's M4 section)
  - `bank_change_requests.approval_id -> approvals(id)` (add in M8)
  - `bank_change_requests.verification_session_id -> verification_sessions(id)` (add in M10/M14)
OPEN QUESTIONS / ITEMS TO VERIFY
- Confirm GitHub Actions CI green for M2-A (the CI step that sets the proofrail_app password has only run locally in a different form)
- Untested: Docker init script on a FRESH Postgres volume; SeaweedFS -s3.iam=false is UNVERIFIED; S3 signed requests with the s3.json key are untested until M2-D
- M2 decisions 2026-12-13: page limit 30 (spec); PDF library pypdfium2 5.15.2 over PyMuPDF (AGPL-3.0 or commercial per PyPI; ADR pending; word-bbox experiment is the first M2-D task). Verified pins: argon2-cffi 25.1.0 (M2-B), python-multipart 0.0.34, boto3 1.44.13, Pillow 13.0.0, pypdfium2 5.15.2 (M2-D). GitHub CI green on 41f11f1.
- Verify `UNVERIFIED_GST_STATE_CODES` and authoritative GSTIN check-character algorithm in M3 (D-007)
COSTS SO FAR
- API spend this month: $0.00   Budget caps set: no (no paid APIs in M0–M1)
NEXT EXACT TASK
- Verify M8 locally (lint, frontend build, unit+Vitest+DB tests, pre-commit), commit/push M8, then finalize dev seed + end-to-end smoke check.
RISKS TO WATCH
- 8 GB RAM on Apple M2: keep local Docker stack lean (especially when adding object storage in M2)
- Never run `pre-commit autoupdate` blindly (can downgrade Gitleaks `v8.30.1`)
