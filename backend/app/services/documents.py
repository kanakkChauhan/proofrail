"""Document upload service.

Invariants:
- No network call runs inside an open database transaction: the authentication
  transaction is committed before the object-store write, and the document rows are
  created in a new transaction afterwards.
- Blob keys are content-addressed (SHA-256), so a failed database transaction leaves
  only an unreferenced blob, and re-uploading identical bytes is harmless.
- The file name sent by the client is never stored or used.
"""

import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.audit import append_audit_event
from app.db.repositories import documents as documents_repo
from app.db.session import set_tenant_context
from app.domain.auth import Principal
from app.domain.documents import (
    INGEST_JOB_KIND,
    MIME_BY_KIND,
    build_raw_key,
    check_doc_type,
    validate_upload,
)
from app.domain.errors import DependencyUnavailableError, ValidationError
from app.services.jobs import JobRunner
from app.storage.object_store import ObjectStore, ObjectStoreError

HEAD_BYTES = 16


@dataclass(frozen=True)
class UploadResult:
    """Outcome of an upload. job_id is None when identical content already existed."""

    document_id: UUID
    version_id: UUID
    job_id: UUID | None
    created: bool


class DocumentService:
    """Validate, store and register uploaded documents; enqueue their ingestion."""

    def __init__(self, settings: Settings, store: ObjectStore, jobs: JobRunner) -> None:
        self._settings = settings
        self._store = store
        self._jobs = jobs

    async def upload(
        self,
        session: AsyncSession,
        principal: Principal,
        *,
        data: bytes,
        doc_type: str,
        vendor_id: UUID | None,
        request_id: str,
    ) -> UploadResult:
        """Store an upload and enqueue ingestion, or return the existing identical version."""
        kind = validate_upload(
            len(data),
            data[:HEAD_BYTES],
            max_bytes=self._settings.max_upload_bytes,
            allowed_mimes=self._settings.allowed_upload_mimes,
        )
        check_doc_type(doc_type)
        mime = MIME_BY_KIND[kind]
        digest = hashlib.sha256(data).digest()
        org_id = principal.org_id
        key = build_raw_key(self._settings.s3_raw_key_template, org_id, digest.hex())

        # The authentication transaction is still open here: reuse it for the cheap checks.
        await set_tenant_context(session, org_id)
        if vendor_id is not None and not await documents_repo.vendor_exists(session, vendor_id):
            raise ValidationError("Unknown vendor.", details={"reason": "unknown_vendor"})
        existing = await documents_repo.get_version_by_sha(session, org_id, digest)
        if existing is not None:
            result = UploadResult(existing.document_id, existing.id, None, False)
            await session.commit()
            return result
        await session.commit()  # end the transaction before any network call

        try:
            await self._store.put(key, data, content_type=mime)
        except ObjectStoreError:
            raise DependencyUnavailableError("Document storage is unavailable.") from None

        await set_tenant_context(session, org_id)
        try:
            async with session.begin_nested():
                version = await documents_repo.create_document_with_version(
                    session,
                    org_id=org_id,
                    doc_type=doc_type,
                    vendor_id=vendor_id,
                    created_by=principal.user_id,
                    storage_key=key,
                    sha256=digest,
                    size_bytes=len(data),
                    mime=mime,
                )
        except IntegrityError:
            # A concurrent upload of identical bytes won the unique (org_id, sha256) race.
            existing = await documents_repo.get_version_by_sha(session, org_id, digest)
            if existing is None:
                raise
            result = UploadResult(existing.document_id, existing.id, None, False)
            await session.commit()
            return result

        document_id, version_id = version.document_id, version.id
        queued = await self._jobs.enqueue(
            session,
            org_id=org_id,
            kind=INGEST_JOB_KIND,
            payload={"version_id": str(version_id)},
            dedupe_key=str(version_id),
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="document.uploaded",
            actor_ref=f"user:{principal.user_id}",
            subject_type="document_version",
            subject_id=version_id,
            payload={
                "document_id": str(document_id),
                "doc_type": doc_type,
                "size_bytes": len(data),
                "mime": mime,
                "sha256": digest.hex(),
            },
            request_id=request_id,
        )
        await session.commit()
        return UploadResult(document_id, version_id, queued.job_id, True)
