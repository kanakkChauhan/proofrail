"""Policy document publishing, retrieval, and invoice policy-claim recording (M5, D-018)."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.audit import append_audit_event
from app.db.models.policies import PolicyChunk, PolicyDocument
from app.domain.errors import PolicyMissingError, ValidationError
from app.domain.policy_rules.limits import (
    ApprovalRequirement,
    ApprovalTier,
    parse_approval_tiers,
    resolve_approval_requirement,
)
from app.policy.chunker import chunk_policy_text
from app.policy.retrieval import PolicyCitation, retrieve_policy_chunks

DEFAULT_POLICY_QUERY = "approval limit invoice threshold"
POLICY_PUBLISHED_EVENT = "policy.published"
INVOICE_POLICY_EVENT = "invoice.policy_evaluated"


@dataclass(frozen=True)
class PublishPolicyResult:
    """Outcome of publishing or idempotently reusing an active policy document."""

    document: PolicyDocument
    chunk_count: int
    created: bool


@dataclass(frozen=True)
class PolicyEvaluationOutcome:
    """Result of evaluating active approval policies for an invoice and recording claims."""

    invoice_id: UUID
    evidence_epoch: int
    grand_total_paise: int
    requirement: ApprovalRequirement
    citations: tuple[PolicyCitation, ...]
    claim_ids: tuple[UUID, ...]
    audited: bool


async def publish_policy_document(
    session: AsyncSession,
    org_id: UUID,
    *,
    code: str,
    title: str,
    body_text: str,
    rules_json: dict[str, Any] | None = None,
    created_by: UUID | None = None,
    actor_ref: str = "system:policy",
    request_id: str = "policy:publish",
) -> PublishPolicyResult:
    """Publish a new active policy document version, chunk it, and audit in one transaction.

    Idempotent: if the current active version for (org_id, code) has the exact same
    SHA-256 content and rules_json, returns it without creating a duplicate version.
    """
    norm_code = code.strip().upper()
    norm_title = title.strip()
    if not norm_code or not norm_title or not body_text.strip():
        raise ValidationError(
            "Policy code, title, and body_text must be non-empty.",
            details={"reason": "empty_policy_field"},
        )
    rules = dict(rules_json) if rules_json is not None else {}
    parse_approval_tiers(rules)  # fail fast on malformed tier rules

    digest = hashlib.sha256(body_text.encode("utf-8")).digest()

    existing_active = (
        await session.execute(
            select(PolicyDocument)
            .where(
                PolicyDocument.org_id == org_id,
                PolicyDocument.code == norm_code,
                PolicyDocument.status == "active",
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    if (
        existing_active is not None
        and bytes(existing_active.content_sha256) == digest
        and existing_active.rules_json == rules
    ):
        existing_chunks = (
            (
                await session.execute(
                    select(PolicyChunk.id).where(
                        PolicyChunk.policy_document_id == existing_active.id
                    )
                )
            )
            .scalars()
            .all()
        )
        return PublishPolicyResult(existing_active, len(existing_chunks), created=False)

    max_ver = (
        await session.execute(
            select(PolicyDocument.version_no)
            .where(PolicyDocument.org_id == org_id, PolicyDocument.code == norm_code)
            .order_by(PolicyDocument.version_no.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    next_ver = (int(max_ver) + 1) if max_ver is not None else 1

    now = datetime.now(UTC)
    if existing_active is not None:
        existing_active.status = "superseded"
        existing_active.effective_to = now
        await session.flush()

    doc = PolicyDocument(
        org_id=org_id,
        code=norm_code,
        title=norm_title,
        version_no=next_ver,
        status="active",
        effective_from=now,
        content_sha256=digest,
        body_text=body_text,
        rules_json=rules,
        created_by=created_by,
    )
    session.add(doc)
    await session.flush()

    drafts = chunk_policy_text(code=norm_code, version_no=next_ver, body_text=body_text)
    if not drafts:
        raise ValidationError(
            "Policy document produced zero chunks.",
            details={"reason": "empty_chunks"},
        )
    for draft in drafts:
        session.add(
            PolicyChunk(
                org_id=org_id,
                policy_document_id=doc.id,
                chunk_no=draft.chunk_no,
                section_heading=draft.section_heading,
                citation_ref=draft.citation_ref,
                content=draft.content,
                char_start=draft.char_start,
                char_end=draft.char_end,
            )
        )
    await session.flush()

    await append_audit_event(
        session,
        org_id=org_id,
        event_type=POLICY_PUBLISHED_EVENT,
        actor_ref=actor_ref,
        subject_type="policy_document",
        subject_id=doc.id,
        payload={
            "policy_document_id": str(doc.id),
            "code": norm_code,
            "version_no": next_ver,
            "chunk_count": len(drafts),
        },
        request_id=request_id,
        created_at=now,
    )
    return PublishPolicyResult(doc, len(drafts), created=True)


async def list_active_policies(session: AsyncSession) -> list[PolicyDocument]:
    """List active policy documents in the current tenant (RLS enforced)."""
    stmt = (
        select(PolicyDocument)
        .where(PolicyDocument.status == "active")
        .order_by(PolicyDocument.code.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def search_policies(
    session: AsyncSession,
    *,
    query: str,
    limit: int = 5,
) -> list[PolicyCitation]:
    """Search active policy chunks using hybrid Postgres FTS + pg_trgm."""
    return await retrieve_policy_chunks(session, query=query, limit=limit)


_LOAD_INVOICE_AMOUNT = text(
    """
    SELECT i.id AS invoice_id,
           i.evidence_epoch AS epoch,
           v.grand_total_paise AS grand_total_paise
    FROM public.invoices AS i
    LEFT JOIN public.invoice_versions AS v
      ON v.id = i.current_version_id
    WHERE i.id = :id
    FOR UPDATE OF i
    """
)

_FIND_VALID_POLICY_CLAIM = text(
    """
    SELECT c.id
    FROM public.claims AS c
    JOIN public.evidence AS e ON e.id = c.evidence_id
    WHERE c.org_id = :org
      AND c.invoice_id = :inv
      AND e.policy_chunk_id = :chunk
      AND c.status = 'valid'
      AND c.evidence_epoch = :epoch
    LIMIT 1
    """
)

_INSERT_POLICY_EVIDENCE = text(
    """
    INSERT INTO public.evidence (
        org_id, invoice_id, policy_chunk_id, field, line_no, raw_text, anchor_status
    )
    VALUES (:org, :inv, :chunk, :field, NULL, :raw_text, 'anchored')
    RETURNING id
    """
)

_INSERT_POLICY_CLAIM = text(
    """
    INSERT INTO public.claims (
        org_id, invoice_id, evidence_id, field, line_no,
        value_raw, anchor_status, status, evidence_epoch
    )
    VALUES (:org, :inv, :ev_id, :field, NULL, :value_raw, 'anchored', 'valid', :epoch)
    RETURNING id
    """
)

_SEEN_POLICY_AUDIT = text(
    """
    SELECT count(*) FROM public.audit_events
    WHERE org_id = :org
      AND event_type = :et
      AND payload->>'invoice_id' = :inv
      AND payload->>'epoch' = :epoch
      AND payload->>'citation_ref' = :citation_ref
      AND payload->>'required_role' = :required_role
    """
)


async def evaluate_invoice_policy(
    session: AsyncSession,
    org_id: UUID,
    invoice_id: UUID,
    *,
    query: str | None = None,
    limit: int = 3,
    actor_ref: str = "system:policy",
    request_id: str | None = None,
) -> PolicyEvaluationOutcome | None:
    """Retrieve policy citations, resolve approval limits, and store policy claims.

    Caller owns the transaction and sets tenant context.
    """
    row = (await session.execute(_LOAD_INVOICE_AMOUNT, {"id": invoice_id})).first()
    if row is None:
        return None
    if row.grand_total_paise is None:
        raise ValidationError(
            "Invoice has no current version amount for policy evaluation.",
            details={"reason": "missing_invoice_amount"},
        )

    search_query = query.strip() if (query and query.strip()) else DEFAULT_POLICY_QUERY
    citations = await retrieve_policy_chunks(session, query=search_query, limit=limit)
    if not citations:
        raise PolicyMissingError(
            "No active policy document matched the invoice policy query.",
            details={"reason": "no_matching_policy_chunks"},
        )

    tiers_source: PolicyCitation | None = None
    tiers: tuple[ApprovalTier, ...] = ()
    for cite in citations:
        candidate = parse_approval_tiers(cite.rules_json)
        if candidate:
            tiers_source = cite
            tiers = candidate
            break
    if tiers_source is None or not tiers:
        raise PolicyMissingError(
            "Retrieved policy documents do not define approval_tiers.",
            details={"reason": "missing_approval_tiers"},
        )

    amount_paise = int(row.grand_total_paise)
    epoch = int(row.epoch)
    requirement = resolve_approval_requirement(
        amount_paise,
        tiers,
        citation_ref=tiers_source.citation_ref,
    )

    claim_ids: list[UUID] = []
    for cite in citations:
        existing_claim = (
            await session.execute(
                _FIND_VALID_POLICY_CLAIM,
                {
                    "org": org_id,
                    "inv": invoice_id,
                    "chunk": cite.chunk_id,
                    "epoch": epoch,
                },
            )
        ).scalar_one_or_none()
        if existing_claim is not None:
            claim_ids.append(existing_claim)
            continue

        field_name = f"policy:{cite.code}"
        ev_id = (
            await session.execute(
                _INSERT_POLICY_EVIDENCE,
                {
                    "org": org_id,
                    "inv": invoice_id,
                    "chunk": cite.chunk_id,
                    "field": field_name,
                    "raw_text": cite.snippet,
                },
            )
        ).scalar_one()
        claim_id = (
            await session.execute(
                _INSERT_POLICY_CLAIM,
                {
                    "org": org_id,
                    "inv": invoice_id,
                    "ev_id": ev_id,
                    "field": field_name,
                    "value_raw": cite.citation_ref,
                    "epoch": epoch,
                },
            )
        ).scalar_one()
        claim_ids.append(claim_id)

    citation_ref = requirement.citation_ref or tiers_source.citation_ref
    seen = (
        await session.execute(
            _SEEN_POLICY_AUDIT,
            {
                "org": org_id,
                "et": INVOICE_POLICY_EVENT,
                "inv": str(invoice_id),
                "epoch": str(epoch),
                "citation_ref": citation_ref,
                "required_role": requirement.required_role,
            },
        )
    ).scalar_one()

    audited = False
    if not seen:
        await append_audit_event(
            session,
            org_id=org_id,
            event_type=INVOICE_POLICY_EVENT,
            actor_ref=actor_ref,
            subject_type="invoice",
            subject_id=invoice_id,
            payload={
                "invoice_id": str(invoice_id),
                "epoch": str(epoch),
                "grand_total_paise": amount_paise,
                "required_role": requirement.required_role,
                "min_approvals": requirement.min_approvals,
                "citation_ref": citation_ref,
                "citations": [c.citation_ref for c in citations],
                "claim_ids": [str(cid) for cid in claim_ids],
            },
            request_id=request_id if request_id is not None else f"policy:{invoice_id}",
            created_at=datetime.now(UTC),
        )
        audited = True

    return PolicyEvaluationOutcome(
        invoice_id=invoice_id,
        evidence_epoch=epoch,
        grand_total_paise=amount_paise,
        requirement=requirement,
        citations=tuple(citations),
        claim_ids=tuple(claim_ids),
        audited=audited,
    )
