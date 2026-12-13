# ADR-0003: SeaweedFS 4.55 Object Storage, `pypdfium2` Subprocess Sandbox, and `proofrail_app` LOGIN

- **Status:** Accepted for decisions 1, 2 and 4. Decision 3 (PDF library) is PROPOSED until licences, PyPI pins and text-word-box support are verified in M2-D.
- **Date:** 2026-12-13

## Context
ADR-0002 removed MinIO from M0 and deferred local S3-compatible object storage selection to M2. M2 also introduces PDF rasterisation/sanitisation and runtime API/worker database access under the non-superuser `proofrail_app` role created in M1 Part C.

## Decisions
1. **Object Storage:** Use SeaweedFS 4.55 pinned by multi-platform digest `chrislusf/seaweedfs@sha256:7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9` (`linux/arm64` manifest verified; released 2026-11-23), bound only to `127.0.0.1:8333` with explicit read-only `-s3.config` (`deploy/seaweedfs/s3.json`, `Read`/`Write`/`List`/`Tagging` only, no `Admin` for the app identity). All application code accesses storage behind an `ObjectStore` protocol with an in-memory fake for unit tests.
2. **Upload Transaction Boundary:** Upload blobs to object storage first using SHA-256 content-addressed keys (`orgs/{org_id}/raw/{sha256}`), then open the PostgreSQL transaction. Never make network calls while a database transaction is open.
3. **PDF Sandbox:** Use `pypdfium2` (licence UNVERIFIED) executed exclusively inside a resource-limited subprocess, never imported or run inside the FastAPI process. PyMuPDF is the library named in the spec; its licence (reported as AGPL-3.0 or commercial) is UNVERIFIED. Decide in M2-D after verifying both.
4. **Runtime DB Role (`proofrail_app`):** Grant `LOGIN` and password exclusively via `deploy/postgres/init-app-role.sh` (Docker) and a CI environment step (GitHub Actions), using SQL-literal escaping (`format('%L')`). Never store passwords or grant `LOGIN` inside Alembic migrations. Fake development credentials exist only in `.env.example` and `deploy/seaweedfs/s3.json`.

## Consequences
- Local Docker stack stays lean on 8 GB Apple M2 (`seaweedfs` memory-limited; `worker` under `profiles: ["worker"]` until M2-C).
- Existing local Postgres volumes require a one-time `ALTER ROLE` or `docker compose down -v` because `/docker-entrypoint-initdb.d/` runs only on empty data directories.
- Bucket `proofrail-dev` will be created via a separate bootstrap step in M2-D (the app S3 identity does not hold `Admin`).
