# Decision Log

## D-001 (2026-12-12): Rename CaseLedger to Proofrail
- **Decision:** Rename the product from CaseLedger to Proofrail (specification v1.0.1, naming and branding only).
- **Reason:** Clearer positioning as the evidence and control layer for AI-powered business operations.
- **Alternatives rejected:** Keeping CaseLedger; publishing packages under the name `proofrail` to PyPI or npm.
- **Consequences:** All code, docs, comments, config, Docker images, and UI use `Proofrail` / `proofrail` (backend package remains `app`, pyproject name `proofrail-backend` with `Private :: Do Not Upload`, frontend `proofrail-web` with `"private": true`). Checks done: the `proofrail` package names on PyPI and npm are held by an unrelated project; GitHub handle, domain, and trademark were not verified. The old name appears only in this entry.

## D-002 (2026-12-12): Remove MinIO from M0; Defer Local Object Storage to M2 (ADR-0002)
- **Decision:** Remove `minio` from M0 `docker-compose.yml` and `.env.example` (Option A of ADR-0002); select local object storage at the start of M2.
- **Reason:** `minio/minio:RELEASE.2025-02-28T09-55-16Z` is denied on Docker Hub; third-party sources report the MinIO Community Edition repo was archived (not verified by me). Object storage is not needed until M2.
- **Alternatives rejected:** Unofficial MinIO mirrors/forks (supply-chain risk); adding an unverified S3 replacement in M0 before M2 requirements exist; local-disk-only storage without S3 parity.
- **Consequences:** M0 runs `postgres`, `api`, and `web` only. Before M2 begins, verify arm64 images for SeaweedFS/RustFS/Garage and introduce an `ObjectStore` interface.
