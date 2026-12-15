"""Persistence queries for documents, versions and pages (repositories never commit)."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.documents import Document, DocumentPage, DocumentVersion
from app.db.models.vendors import Vendor


@dataclass(frozen=True)
class NewPage:
    """A rendered page ready to be stored."""

    page_no: int
    image_key: str
    width_px: int
    height_px: int
    text_words: list[dict[str, Any]] | None


async def vendor_exists(session: AsyncSession, vendor_id: UUID) -> bool:
    """True if the vendor is visible in the current tenant."""
    stmt = select(Vendor.id).where(Vendor.id == vendor_id)
    return (await session.execute(stmt)).scalar_one_or_none() is not None


async def get_version_by_sha(
    session: AsyncSession,
    org_id: UUID,
    sha256: bytes,
) -> DocumentVersion | None:
    """Find a stored version by content digest within one organization."""
    stmt = (
        select(DocumentVersion)
        .where(DocumentVersion.org_id == org_id, DocumentVersion.sha256 == sha256)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_version(
    session: AsyncSession,
    version_id: UUID,
    *,
    for_update: bool = False,
) -> DocumentVersion | None:
    """Load a version in the current tenant, optionally locking its row."""
    stmt = (
        select(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_document(session: AsyncSession, document_id: UUID) -> Document | None:
    """Load a document header in the current tenant."""
    stmt = (
        select(Document).where(Document.id == document_id).execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_pages(session: AsyncSession, version_id: UUID) -> list[DocumentPage]:
    """Load a version's pages in page order."""
    stmt = (
        select(DocumentPage)
        .where(DocumentPage.document_version_id == version_id)
        .order_by(DocumentPage.page_no)
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars().all())


async def create_document_with_version(
    session: AsyncSession,
    *,
    org_id: UUID,
    doc_type: str,
    vendor_id: UUID | None,
    created_by: UUID,
    storage_key: str,
    sha256: bytes,
    size_bytes: int,
    mime: str,
) -> DocumentVersion:
    """Insert a document and its first version (status received) in one flush sequence."""
    document = Document(
        org_id=org_id,
        doc_type=doc_type,
        vendor_id=vendor_id,
        created_by=created_by,
    )
    session.add(document)
    await session.flush()
    version = DocumentVersion(
        org_id=org_id,
        document_id=document.id,
        version_no=1,
        storage_key=storage_key,
        sha256=sha256,
        size_bytes=size_bytes,
        mime=mime,
        status="received",
        uploaded_by=created_by,
    )
    session.add(version)
    await session.flush()
    document.current_version_id = version.id
    await session.flush()
    return version


async def insert_pages(
    session: AsyncSession,
    *,
    org_id: UUID,
    version_id: UUID,
    pages: list[NewPage],
) -> None:
    """Insert page rows for a version."""
    session.add_all(
        DocumentPage(
            org_id=org_id,
            document_version_id=version_id,
            page_no=p.page_no,
            image_key=p.image_key,
            width_px=p.width_px,
            height_px=p.height_px,
            text_words=p.text_words,
        )
        for p in pages
    )
    await session.flush()
