# ADR-0002: Remove MinIO from M0 and Select Local Object Storage in M2

- **Date:** 2026-12-12
- **Status:** Accepted

## Context
The original M0 plan included `minio/minio:RELEASE.2025-02-28T09-55-16Z` in `docker-compose.yml` for local S3-compatible object storage. A local arm64 pull check confirmed `minio/minio:RELEASE.2025-02-28T09-55-16Z` is denied on Docker Hub. According to third-party reports (not independently verified by me), MinIO's Community Edition repository has been archived and its community images withdrawn from Docker Hub and quay.io; the exact archive date and image withdrawal timing have not been verified by me. Object storage is not used in M0 or M1; it is first required in M2 (multimodal invoice ingestion).

## Options Considered
- **Option A (Chosen):** Remove MinIO from M0 `docker-compose.yml` and choose local object storage at the start of M2.
- **Option B:** Use a pinned unofficial mirror or community fork of MinIO. Rejected due to supply-chain trust risk and unverified maintenance/arm64 status.
- **Option C:** Adopt another S3-compatible server (RustFS, SeaweedFS, or Garage) immediately in M0. Deferred to M2 to avoid running an unused container on 8 GB RAM before M2 defines exact S3 requirements.
- **Option D:** Local-disk storage behind an interface in development. Useful for unit tests in M2, but insufficient alone for testing S3 SDK behavior locally.

## Decision
Adopt **Option A** for M0: run only `postgres`, `api`, and `web` in `docker-compose.yml`. At the start of M2, define an `ObjectStore` interface (for fast unit tests) and evaluate an active S3-compatible server (such as SeaweedFS or RustFS) for local Docker Compose and integration tests after verifying arm64 images.

## Official Pages to Verify Before M2
- RustFS: https://github.com/rustfs/rustfs , https://docs.rustfs.com
- SeaweedFS: https://github.com/seaweedfs/seaweedfs , https://hub.docker.com/r/chrislusf/seaweedfs/tags
- Garage: https://garagehq.deuxfleurs.fr/documentation/quick-start/ , https://garagehq.deuxfleurs.fr/reference_manual/s3_compatibility.html

## Consequences
- M0 is unblocked with verified arm64 images only (`pgvector/pgvector:pg16`, `python:3.12.13-slim-bookworm`, `node:24.5.0-slim`).
- Lower local RAM footprint during M0 and M1.
- `docker-compose.yml` and `.env.example` will be updated in M2 when object storage is added.
