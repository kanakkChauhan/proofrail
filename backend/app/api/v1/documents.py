"""Document routes: upload and status."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel

from app.api.deps import DbSession, DocSvc, RequestId, require_csrf, require_permission
from app.config import get_settings
from app.db.repositories import documents as documents_repo
from app.domain.auth import Principal
from app.domain.errors import NotFoundError

router = APIRouter(prefix="/documents", tags=["documents"])

UploadPrincipal = Annotated[Principal, Depends(require_permission("document.upload"))]
ReadPrincipal = Annotated[Principal, Depends(require_permission("document.read"))]


class UploadResponse(BaseModel):
    """Result of an upload. duplicate is true when identical content already existed."""

    document_id: UUID
    version_id: UUID
    job_id: UUID | None
    duplicate: bool


class PageOut(BaseModel):
    """A rendered page (word boxes are not included here)."""

    page_no: int
    width_px: int
    height_px: int
    has_text: bool


class VersionOut(BaseModel):
    """Processing state of a stored version."""

    id: UUID
    version_no: int
    status: str
    reject_reason: str | None
    page_count: int | None
    size_bytes: int
    mime: str


class DocumentOut(BaseModel):
    """A document with its current version and pages."""

    id: UUID
    doc_type: str
    vendor_id: UUID | None
    created_at: datetime
    current_version: VersionOut | None
    pages: list[PageOut]


@router.post(
    "",
    response_model=UploadResponse,
    status_code=202,
    dependencies=[Depends(require_csrf)],
)
async def upload_document(
    response: Response,
    principal: UploadPrincipal,
    session: DbSession,
    docs: DocSvc,
    request_id: RequestId,
    file: Annotated[UploadFile, File()],
    doc_type: Annotated[str, Form()],
    vendor_id: Annotated[UUID | None, Form()] = None,
) -> UploadResponse:
    """Accept a document: 202 when new, 200 when identical content already exists."""
    data = await file.read(get_settings().max_upload_bytes + 1)
    await file.close()
    result = await docs.upload(
        session,
        principal,
        data=data,
        doc_type=doc_type,
        vendor_id=vendor_id,
        request_id=request_id,
    )
    if not result.created:
        response.status_code = 200
    return UploadResponse(
        document_id=result.document_id,
        version_id=result.version_id,
        job_id=result.job_id,
        duplicate=not result.created,
    )


@router.get("/{document_id}", response_model=DocumentOut)
async def read_document(
    document_id: UUID,
    _principal: ReadPrincipal,
    session: DbSession,
) -> DocumentOut:
    """Return a document, its current version state and its pages."""
    document = await documents_repo.get_document(session, document_id)
    if document is None:
        raise NotFoundError("Document not found.")
    version_out: VersionOut | None = None
    pages_out: list[PageOut] = []
    if document.current_version_id is not None:
        version = await documents_repo.get_version(session, document.current_version_id)
        if version is not None:
            version_out = VersionOut(
                id=version.id,
                version_no=version.version_no,
                status=version.status,
                reject_reason=version.reject_reason,
                page_count=version.page_count,
                size_bytes=version.size_bytes,
                mime=version.mime,
            )
            pages_out = [
                PageOut(
                    page_no=p.page_no,
                    width_px=p.width_px,
                    height_px=p.height_px,
                    has_text=p.text_words is not None,
                )
                for p in await documents_repo.get_pages(session, version.id)
            ]
    out = DocumentOut(
        id=document.id,
        doc_type=document.doc_type,
        vendor_id=document.vendor_id,
        created_at=document.created_at,
        current_version=version_out,
        pages=pages_out,
    )
    await session.commit()
    return out
