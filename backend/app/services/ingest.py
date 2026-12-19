"""Document ingestion job handler: sandboxed rasterise, page storage, database update.

Invariants:
- The sandbox and every object-store call run outside any database transaction.
- Writes are idempotent: page keys are deterministic, the version row is locked and its
  status re-checked, and a re-run after a crash finds the version already processed.
- Rejections mark the version rejected and complete the job; only infrastructure
  failures are retried, and the final attempt of a crashing file rejects it.
"""

import asyncio
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.audit import append_audit_event
from app.db.repositories import documents as documents_repo
from app.db.repositories import jobs as jobs_repo
from app.db.session import set_tenant_context
from app.domain.documents import EXTRACT_JOB_KIND, build_page_key, kind_for_mime
from app.domain.errors import ValidationError
from app.domain.jobs import PermanentJobError
from app.sandbox.rasterise import RasterResult, SandboxError, limits_from_settings, rasterise
from app.services.jobs import ClaimedJob
from app.storage.object_store import ObjectStore

logger = logging.getLogger(__name__)

AUDIT_ACTOR = "system:ingest"


def _version_id(job: ClaimedJob) -> UUID:
    try:
        return UUID(str(job.payload.get("version_id")))
    except ValueError:
        raise PermanentJobError("invalid job payload") from None


class DocumentIngestor:
    """Turn an uploaded document version into stored pages and word boxes."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        store: ObjectStore,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._store = store

    async def handle(self, job: ClaimedJob) -> None:
        """Process one document.ingest job."""
        version_id = _version_id(job)
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            version = await documents_repo.get_version(session, version_id)
            if version is None:
                raise PermanentJobError("document version not found")
            if version.status != "received":
                return
            storage_key, mime = version.storage_key, version.mime
        try:
            kind = kind_for_mime(mime)
        except ValidationError:
            await self._reject(job, version_id, "unsupported_type")
            return

        data = await self._store.get(storage_key)
        try:
            async with rasterise(data, kind, limits_from_settings(self._settings)) as raster:
                pages = await self._store_pages(job.org_id, version_id, raster)
        except ValidationError as exc:
            reason = exc.details.get("reason")
            await self._reject(job, version_id, reason if isinstance(reason, str) else "rejected")
            return
        except SandboxError as exc:
            if job.attempts >= job.max_attempts:
                await self._reject(job, version_id, f"sandbox_{exc.reason}")
                return
            raise
        await self._finish(job, version_id, pages)

    async def _store_pages(
        self,
        org_id: UUID,
        version_id: UUID,
        raster: RasterResult,
    ) -> list[documents_repo.NewPage]:
        stored: list[documents_repo.NewPage] = []
        for page in raster.pages:
            key = build_page_key(org_id, version_id, page.page_no)
            png = await asyncio.to_thread(page.image_path.read_bytes)
            await self._store.put(key, png, content_type="image/png")
            words: list[dict[str, Any]] | None = None
            if page.has_text:
                words = [{"text": w.text, "box": [w.x0, w.y0, w.x1, w.y1]} for w in page.words]
            stored.append(
                documents_repo.NewPage(
                    page_no=page.page_no,
                    image_key=key,
                    width_px=page.width_px,
                    height_px=page.height_px,
                    text_words=words,
                )
            )
        return stored

    async def _finish(
        self,
        job: ClaimedJob,
        version_id: UUID,
        pages: list[documents_repo.NewPage],
    ) -> None:
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            version = await documents_repo.get_version(session, version_id, for_update=True)
            if version is None:
                raise PermanentJobError("document version not found")
            if version.status != "received":
                return
            await documents_repo.insert_pages(
                session,
                org_id=job.org_id,
                version_id=version_id,
                pages=pages,
            )
            version.page_count = len(pages)
            version.status = "processed"
            document = await documents_repo.get_document(session, version.document_id)
            if document is not None and document.doc_type == "invoice":
                await jobs_repo.enqueue(
                    session,
                    org_id=job.org_id,
                    kind=EXTRACT_JOB_KIND,
                    payload={"version_id": str(version_id)},
                    max_attempts=self._settings.job_max_attempts,
                    dedupe_key=str(version_id),
                    run_at=None,
                )
            await append_audit_event(
                session,
                org_id=job.org_id,
                event_type="document.processed",
                actor_ref=AUDIT_ACTOR,
                subject_type="document_version",
                subject_id=version_id,
                payload={
                    "page_count": len(pages),
                    "pages_with_text": sum(1 for p in pages if p.text_words is not None),
                },
                request_id=f"job:{job.job_id}",
            )
            await session.commit()
        logger.info("document processed version=%s pages=%s", version_id, len(pages))

    async def _reject(self, job: ClaimedJob, version_id: UUID, reason: str) -> None:
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            version = await documents_repo.get_version(session, version_id, for_update=True)
            if version is None or version.status != "received":
                return
            version.status = "rejected"
            version.reject_reason = reason
            await append_audit_event(
                session,
                org_id=job.org_id,
                event_type="document.rejected",
                actor_ref=AUDIT_ACTOR,
                subject_type="document_version",
                subject_id=version_id,
                payload={"reason": reason},
                request_id=f"job:{job.job_id}",
            )
            await session.commit()
        logger.info("document rejected version=%s reason=%s", version_id, reason)
