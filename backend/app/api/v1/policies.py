"""Policy document and retrieval routes (M5)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DbSession, RequestId, require_csrf, require_permission
from app.domain.auth import Principal
from app.services import policies as policies_svc

router = APIRouter(prefix="/policies", tags=["policies"])

PolicyReadPrincipal = Annotated[Principal, Depends(require_permission("policy.read"))]
PolicyWritePrincipal = Annotated[Principal, Depends(require_permission("policy.write"))]


class PublishPolicyRequest(BaseModel):
    """Request payload to publish a new versioned policy document."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    body_text: str = Field(min_length=1, max_length=100_000)
    rules_json: dict[str, Any] = Field(default_factory=dict)


class PolicyDocumentOut(BaseModel):
    """Published policy document summary."""

    id: UUID
    code: str
    title: str
    version_no: int
    status: str
    rules_json: dict[str, Any]
    chunk_count: int | None = None
    created: bool | None = None


class PolicyCitationOut(BaseModel):
    """Ranked policy chunk citation returned by hybrid FTS + pg_trgm search."""

    chunk_id: UUID
    policy_document_id: UUID
    code: str
    title: str
    version_no: int
    chunk_no: int
    section_heading: str
    citation_ref: str
    snippet: str
    score: float


@router.post(
    "",
    response_model=PolicyDocumentOut,
    status_code=201,
    dependencies=[Depends(require_csrf)],
)
async def publish_policy(
    body: PublishPolicyRequest,
    principal: PolicyWritePrincipal,
    session: DbSession,
    request_id: RequestId,
) -> PolicyDocumentOut:
    """Publish a new active policy document version and index its chunks."""
    res = await policies_svc.publish_policy_document(
        session,
        principal.org_id,
        code=body.code,
        title=body.title,
        body_text=body.body_text,
        rules_json=body.rules_json,
        created_by=principal.user_id,
        actor_ref=f"user:{principal.user_id}",
        request_id=request_id,
    )
    await session.commit()
    return PolicyDocumentOut(
        id=res.document.id,
        code=res.document.code,
        title=res.document.title,
        version_no=res.document.version_no,
        status=res.document.status,
        rules_json=dict(res.document.rules_json),
        chunk_count=res.chunk_count,
        created=res.created,
    )


@router.get("", response_model=list[PolicyDocumentOut])
async def list_policies(
    _principal: PolicyReadPrincipal,
    session: DbSession,
) -> list[PolicyDocumentOut]:
    """List active policy documents for the current tenant."""
    docs = await policies_svc.list_active_policies(session)
    return [
        PolicyDocumentOut(
            id=d.id,
            code=d.code,
            title=d.title,
            version_no=d.version_no,
            status=d.status,
            rules_json=dict(d.rules_json),
        )
        for d in docs
    ]


@router.get("/search", response_model=list[PolicyCitationOut])
async def search_policies(
    _principal: PolicyReadPrincipal,
    session: DbSession,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> list[PolicyCitationOut]:
    """Search active policy chunks using Postgres FTS + pg_trgm with citations."""
    hits = await policies_svc.search_policies(session, query=q, limit=limit)
    return [
        PolicyCitationOut(
            chunk_id=h.chunk_id,
            policy_document_id=h.policy_document_id,
            code=h.code,
            title=h.title,
            version_no=h.version_no,
            chunk_no=h.chunk_no,
            section_heading=h.section_heading,
            citation_ref=h.citation_ref,
            snippet=h.snippet,
            score=h.score,
        )
        for h in hits
    ]
