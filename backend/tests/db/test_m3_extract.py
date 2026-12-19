"""M3-E: upload -> ingest -> extract with real commits, real sandbox and the rule-based gateway.

Rows persist (append-only tables); every run uses a new org slug.
"""

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.fake_gateway import FakeGateway
from app.ai.gateway import GatewayError, ModelGateway
from app.ai.rule_gateway import RuleBasedGateway
from app.config import Settings, get_settings
from app.db.models.audit import AuditEvent
from app.db.models.documents import ExtractionRun
from app.db.models.identity import Organization, User
from app.db.models.jobs import Job
from app.db.models.transactions import Invoice, InvoiceLine, InvoiceVersion
from app.db.models.vendors import Vendor
from app.db.session import build_engine, build_session_factory
from app.domain.auth import Principal
from app.domain.documents import EXTRACT_JOB_KIND, INGEST_JOB_KIND
from app.services.documents import DocumentService, UploadResult
from app.services.extract import InvoiceExtractor
from app.services.ingest import DocumentIngestor
from app.services.jobs import ClaimedJob, JobRunner
from app.storage.object_store import InMemoryObjectStore
from tests.unit.test_sandbox_rasterise import build_pdf, png_bytes

FIXED_NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
ACCOUNT = "123456789012"


def invoice_lines(number: str = "INV-2026-001", extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    return (
        "TAX INVOICE",
        "Acme Traders Pvt Ltd",
        "GSTIN: 27AAPFU0939F1ZV",
        f"Invoice No: {number}",
        "Date: 01/12/2026",
        "Widget 8471 10 Nos 1,000.00 10,000.00 18%",
        "Taxable Value 10,000.00",
        "CGST 900.00",
        "SGST 900.00",
        "Grand Total 11,800.00",
        f"A/c No: {ACCOUNT}",
        "IFSC: HDFC0001234",
        *extra,
    )


@dataclass
class Env:
    admin: async_sessionmaker[AsyncSession]
    app: async_sessionmaker[AsyncSession]
    org_id: UUID
    vendor_id: UUID | None
    principal: Principal
    docs: DocumentService
    runner: JobRunner
    extractor: InvoiceExtractor
    settings: Settings


@asynccontextmanager
async def make_env(
    *,
    with_vendor: bool = True,
    gateway: ModelGateway | None = None,
    **overrides: Any,
) -> AsyncIterator[Env]:
    admin_engine = build_engine()
    app_engine = build_engine(get_settings().app_database_url.get_secret_value())
    admin = build_session_factory(admin_engine)
    app = build_session_factory(app_engine)
    settings = Settings(job_lease_seconds=30, job_heartbeat_seconds=5.0, **overrides)
    vendor_id: UUID | None = None
    async with admin() as session:
        await session.execute(
            text(
                "UPDATE public.jobs SET state = 'dead' "
                "WHERE kind IN ('document.ingest', 'document.extract') "
                "AND state IN ('queued', 'running')"
            )
        )
        org = Organization(
            name="Extract Test Org",
            slug=f"extract-{uuid4().hex[:8]}",
            settings={"state_code": "27"},
        )
        session.add(org)
        await session.flush()
        user = User(
            org_id=org.id,
            email=f"user-{uuid4().hex[:6]}@synthetic.invalid",
            display_name="Uploader",
            password_hash="fake_argon2id_hash_placeholder",
            status="active",
        )
        session.add(user)
        if with_vendor:
            vendor = Vendor(
                org_id=org.id,
                code="ACME",
                legal_name="Acme Traders Pvt Ltd",
                gstin="27AAPFU0939F1ZV",
                state_code="27",
                status="active",
            )
            session.add(vendor)
            await session.flush()
            vendor_id = vendor.id
        await session.commit()
        org_id, user_id = org.id, user.id
    store = InMemoryObjectStore()
    runner = JobRunner(app, settings, "worker-test")
    extractor = InvoiceExtractor(
        app,
        settings,
        gateway if gateway is not None else RuleBasedGateway(),
        clock=lambda: FIXED_NOW,
    )
    runner.register(INGEST_JOB_KIND, DocumentIngestor(app, settings, store).handle)
    runner.register(EXTRACT_JOB_KIND, extractor.handle)
    principal = Principal(
        org_id=org_id,
        user_id=user_id,
        session_id=uuid4(),
        display_name="Uploader",
        roles=frozenset(),
        permissions=frozenset(),
        csrf_hash=b"unused",
    )
    try:
        yield Env(
            admin=admin,
            app=app,
            org_id=org_id,
            vendor_id=vendor_id,
            principal=principal,
            docs=DocumentService(settings, store, JobRunner(app, settings, "api")),
            runner=runner,
            extractor=extractor,
            settings=settings,
        )
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()


async def upload(env: Env, data: bytes, doc_type: str = "invoice") -> UploadResult:
    async with env.app() as session:
        return await env.docs.upload(
            session,
            env.principal,
            data=data,
            doc_type=doc_type,
            vendor_id=None,
            request_id="req-extract",
        )


async def process(env: Env, data: bytes) -> UploadResult:
    """Upload, then run the ingest job and the extract job it queues."""
    result = await upload(env, data)
    assert await env.runner.run_once() is True
    assert await env.runner.run_once() is True
    return result


async def invoice_of(env: Env, document_id: UUID) -> Invoice:
    async with env.admin() as session:
        stmt = select(Invoice).where(Invoice.source_document_id == document_id)
        return (await session.execute(stmt)).scalar_one()


async def run_of(env: Env, version_id: UUID) -> ExtractionRun:
    async with env.admin() as session:
        stmt = select(ExtractionRun).where(ExtractionRun.document_version_id == version_id)
        return (await session.execute(stmt)).scalar_one()


async def test_clean_invoice_is_extracted_validated_and_stored() -> None:
    async with make_env() as env:
        up = await process(env, build_pdf(lines=invoice_lines()))
        invoice = await invoice_of(env, up.document_id)
        run = await run_of(env, up.version_id)

        assert invoice.status == "VALIDATING"
        assert invoice.vendor_id == env.vendor_id
        assert (invoice.invoice_number_norm, invoice.fiscal_year) == ("INV2026001", "2026-27")
        assert (run.strategy, run.status, run.risk_tier) == ("baseline_b1", "succeeded", "AUTO")
        assert run.cost_micro_usd == 0

        async with env.admin() as session:
            version = (
                await session.execute(
                    select(InvoiceVersion).where(InvoiceVersion.id == invoice.current_version_id)
                )
            ).scalar_one()
            lines = (
                (
                    await session.execute(
                        select(InvoiceLine).where(InvoiceLine.invoice_version_id == version.id)
                    )
                )
                .scalars()
                .all()
            )
            events = (
                (
                    await session.execute(
                        select(AuditEvent.event_type).where(AuditEvent.org_id == env.org_id)
                    )
                )
                .scalars()
                .all()
            )
        assert (version.taxable_paise, version.cgst_paise, version.sgst_paise) == (
            1_000_000,
            90_000,
            90_000,
        )
        assert (version.igst_paise, version.grand_total_paise) == (0, 1_180_000)
        assert version.payee_ifsc == "HDFC0001234"
        key = env.settings.payee_hmac_key.get_secret_value().encode()
        expected = hmac.new(key, ACCOUNT.encode(), hashlib.sha256).digest()
        assert bytes(version.payee_account_hmac or b"") == expected
        assert len(lines) == 1
        assert (lines[0].description, lines[0].hsn_sac, lines[0].qty) == ("Widget", "8471", 10)
        assert (lines[0].unit_price_paise, lines[0].taxable_paise) == (100_000, 1_000_000)

        dumped = json.dumps(run.result)
        assert ACCOUNT not in dumped
        assert "****9012" in dumped
        assert {"document.uploaded", "document.processed", "invoice.extracted"} <= set(events)


async def test_unknown_vendor_requires_review() -> None:
    async with make_env(with_vendor=False) as env:
        up = await process(env, build_pdf(lines=invoice_lines()))
        invoice = await invoice_of(env, up.document_id)
        run = await run_of(env, up.version_id)
        assert invoice.vendor_id is None
        assert invoice.status == "EXTRACTION_REVIEW"
        assert run.risk_tier == "REVIEW"
        assert "unknown_vendor" in run.result["risk"]["reasons"]


async def test_exact_duplicate_is_blocked_without_breaking_the_unique_index() -> None:
    async with make_env() as env:
        first = await process(env, build_pdf(lines=invoice_lines()))
        second = await process(env, build_pdf(lines=invoice_lines(extra=("Page 1 of 1",))))
        original = await invoice_of(env, first.document_id)
        duplicate = await invoice_of(env, second.document_id)
        run = await run_of(env, second.version_id)
        assert original.status == "VALIDATING"
        assert duplicate.status == "DUPLICATE_BLOCKED"
        assert duplicate.invoice_number_norm.startswith("INV2026001~DUP~")
        assert run.risk_tier == "BLOCK"
        assert "duplicate_invoice" in run.result["risk"]["reasons"]
        assert run.result["duplicate_of"] == str(original.id)


async def test_a_scan_without_a_text_layer_records_a_failed_run() -> None:
    async with make_env() as env:
        up = await process(env, png_bytes())
        invoice = await invoice_of(env, up.document_id)
        run = await run_of(env, up.version_id)
        assert (run.status, run.risk_tier, run.result["error"]) == (
            "failed",
            "REVIEW",
            "no_text_layer",
        )
        assert invoice.status == "EXTRACTION_REVIEW"
        assert invoice.current_version_id is None


async def test_rerunning_the_job_creates_no_second_invoice() -> None:
    async with make_env() as env:
        up = await process(env, build_pdf(lines=invoice_lines()))
        await env.extractor.handle(
            ClaimedJob(
                job_id=uuid4(),
                org_id=env.org_id,
                kind=EXTRACT_JOB_KIND,
                payload={"version_id": str(up.version_id)},
                attempts=2,
                max_attempts=5,
            )
        )
        async with env.admin() as session:
            count = (
                await session.execute(
                    select(func.count()).select_from(Invoice).where(Invoice.org_id == env.org_id)
                )
            ).scalar_one()
        assert count == 1


async def test_the_monthly_budget_stops_the_model_call_and_records_a_failed_run() -> None:
    async with make_env(
        ai_monthly_budget_micro_usd=1,
        ai_input_micro_usd_per_mtok=1_000_000,
        ai_output_micro_usd_per_mtok=1_000_000,
    ) as env:
        up = await process(env, build_pdf(lines=invoice_lines()))
        run = await run_of(env, up.version_id)
        assert (run.status, run.result["error"]) == ("failed", "budget_exceeded")


async def test_retryable_gateway_errors_retry_then_record_a_failure() -> None:
    gateway = FakeGateway(
        [GatewayError("rate_limited", retryable=True), GatewayError("rate_limited", retryable=True)]
    )
    async with make_env(gateway=gateway) as env:
        up = await upload(env, build_pdf(lines=invoice_lines()))
        assert await env.runner.run_once() is True  # ingest; the extract job stays queued

        def job(attempts: int) -> ClaimedJob:
            return ClaimedJob(
                job_id=uuid4(),
                org_id=env.org_id,
                kind=EXTRACT_JOB_KIND,
                payload={"version_id": str(up.version_id)},
                attempts=attempts,
                max_attempts=5,
            )

        with pytest.raises(GatewayError):
            await env.extractor.handle(job(1))
        await env.extractor.handle(job(5))
        run = await run_of(env, up.version_id)
        assert (run.status, run.result["error"]) == ("failed", "gateway_rate_limited")


async def test_only_invoices_queue_an_extraction_job() -> None:
    async with make_env() as env:
        await upload(env, build_pdf(lines=invoice_lines()), doc_type="po")
        assert await env.runner.run_once() is True
        async with env.admin() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(Job.org_id == env.org_id, Job.kind == EXTRACT_JOB_KIND)
                )
            ).scalar_one()
        assert count == 0
