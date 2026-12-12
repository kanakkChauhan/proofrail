PROJECT_STATE (update at every checkpoint)
Date/time of last update: 2026-12-12
Current milestone: M0 - Foundation   Status: local checks done, CI not yet run
Checkpoint reached (C1-C5): none
COMPLETED WORK
- M0: root configs, CI workflow, ADR-0001, ADR-0002, DECISION_LOG (D-001, D-002), section 23.2 skeleton (52 .gitkeep), backend (/healthz + 1 pytest), frontend (Vite/React/TS + 1 Vitest), Dockerfile.api, Dockerfile.web, Makefile
REPOSITORY STATE
- Branch: main                Last commit: none yet
- Directory changes since the spec tree (additions or removals): added repo-root .dockerignore (small M0 addition); docs/handoff/SPEC_v1.0.1.md to be added by owner
- Migrations applied (latest revision id): none (Alembic starts in M1)
- Services running locally: none (make down run)
IMPORTANT DECISIONS (ADR ids and one-line summaries)
- ADR-0001: State machines, not LangGraph
- ADR-0002: Remove MinIO from M0; choose local object storage in M2
- D-001: Rename CaseLedger -> Proofrail
- D-002: Remove MinIO from M0 per ADR-0002 (Option A)
MODELS AND EXTERNAL SERVICES (verified dates)
- Model IDs pinned (models.yaml): none yet (M3+)
- LiveKit / STT / TTS / hosting choices and verified prices: none yet (M13+)
- Tooling pins verified 2026-12-12: gitleaks v8.30.1 (2026-03-21, manual pin), actions/checkout v7.0.1 (2026-07-20), setup-uv v10.4.0 (2026-11-20), setup-node v7.1.0 (2026-10-08), pnpm/action-setup v6.1.1 (2026-11-03), ruff-pre-commit v0.17.6 (2026-11-19)
TESTS
- Last full run: 2026-12-12 local (macOS arm64, Node 24.5.0, pnpm 12.24.0, Python 3.12.13)  Command: make lint; make test; make up
- Passing: ruff, mypy, eslint, tsc, pytest 1 passed, vitest 1 passed; compose: postgres healthy, /healthz 200, web 5173 200
- Failing: none locally. GitHub Actions CI not yet run
- Not yet written but required by the milestone: none
EVALUATION RUNS (real only)
- none yet
KNOWN BUGS AND DEBT
- mypy note: unused section app.domain until M1 adds files
- pytest deprecation warnings (opentelemetry._logs, starlette TestClient with httpx) from pinned versions; harmless
- /healthz can reset connection if hit within ~1s of container start; no compose healthcheck for api yet
OPEN QUESTIONS / ITEMS TO VERIFY
- Does pnpm/action-setup v6.1.1 handle pnpm 12 via packageManager in CI? (first CI run decides)
- Verify arm64 S3-compatible local storage image before M2
COSTS SO FAR
- API spend this month: $0.00   Budget caps set: no (no paid APIs in M0)
NEXT EXACT TASK
- pre-commit install, git add, check status, commit, push main, watch first CI run
RISKS TO WATCH
- 8 GB RAM on Apple M2: keep local Docker stack lean
- gitleaks pinned manually: never run pre-commit autoupdate
