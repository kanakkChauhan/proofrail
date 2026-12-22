"""Invoice extraction job handler (document.extract).

Invariants:
- The model call runs outside any database transaction (read, call, then one write).
- The handler is idempotent: an invoice that already exists for the document wins.
- The payee account number is never stored or logged: only an HMAC and its last four
  digits in the run record. Exact duplicates are stored with a '~DUP~' marker on the
  normalised number so the unique index on active invoices still holds.
"""

import hashlib
import hmac
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.budget import BudgetedGateway
from app.ai.gateway import GatewayError, ModelGateway
from app.config import Settings
from app.db.audit import append_audit_event
from app.db.models.identity import Organization
from app.db.repositories import documents as documents_repo
from app.db.repositories import invoices as invoices_repo
from app.db.session import set_tenant_context
from app.domain.ai import ModelPrice
from app.domain.anchoring import PageWords, words_from_json
from app.domain.errors import BudgetExceededError, ValidationError
from app.domain.indian_ids import validate_bank_account_number, validate_ifsc
from app.domain.invoice import InvoiceData, Issue, ValidationContext, validate_invoice
from app.domain.jobs import PermanentJobError
from app.domain.money import Money
from app.domain.parsing import fiscal_year_for, normalize_invoice_number
from app.domain.risk import RiskAssessment, assess_risk
from app.extraction.pipeline import ExtractionOutcome, extract_invoice
from app.extraction.prompts import PROMPT_VERSION
from app.extraction.vision import extract_invoice_vision
from app.services import guard_run
from app.services import provenance as provenance_service
from app.services.jobs import ClaimedJob
from app.storage.object_store import ObjectNotFoundError, ObjectStore, S3ObjectStore

logger = logging.getLogger(__name__)

AUDIT_ACTOR = "system:extract"
UNKNOWN_PREFIX = "UNKNOWN-"
DUPLICATE_MARKER = "~DUP~"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _version_id(job: ClaimedJob) -> UUID:
    try:
        return UUID(str(job.payload.get("version_id")))
    except ValueError:
        raise PermanentJobError("invalid job payload") from None


def _paise(value: Money | None) -> int:
    return 0 if value is None else value.amount_paise


def _round_paise(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _mask(value: str) -> str:
    return "****" + value[-4:] if len(value) > 4 else "****"


def _valid_ifsc(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return validate_ifsc(value)
    except ValidationError:
        return None


def _account_hmac(account: str | None, key: bytes) -> bytes | None:
    if account is None:
        return None
    try:
        validate_bank_account_number(account)
    except ValidationError:
        return None
    return hmac.new(key, account.encode("ascii"), hashlib.sha256).digest()


def _result_json(
    outcome: ExtractionOutcome,
    issues: list[Issue],
    risk: RiskAssessment,
    duplicate_of: UUID | None,
    strategy: str,
) -> dict[str, Any]:
    fields = []
    for f in outcome.fields:
        raw = _mask(f.raw) if f.field == "payee_account_number" else f.raw
        fields.append(
            {
                "field": f.field,
                "line_no": f.line_no,
                "raw": raw,
                "status": f.anchor.status,
                "kind": f.anchor.kind,
                "page_no": f.anchor.page_no,
                "box": list(f.anchor.box) if f.anchor.box is not None else None,
                "match_count": f.anchor.match_count,
            }
        )
    return {
        "prompt_version": outcome.prompt_version,
        "model_id": outcome.model_id,
        "strategy": strategy,
        "usage": {
            "input_tokens": outcome.usage.input_tokens,
            "output_tokens": outcome.usage.output_tokens,
        },
        "fields": fields,
        "issues": [
            {"code": i.code, "severity": i.severity, "field": i.field, "details": i.details}
            for i in issues
        ],
        "risk": {"tier": risk.tier, "reasons": list(risk.reasons)},
        "duplicate_of": str(duplicate_of) if duplicate_of is not None else None,
    }


class InvoiceExtractor:
    """Extract, validate and persist an invoice from a processed document."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        gateway: ModelGateway,
        clock: Callable[[], datetime] | None = None,
        store: ObjectStore | None = None,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._gateway = gateway
        self._clock: Callable[[], datetime] = clock if clock is not None else _utc_now
        self._price = ModelPrice(
            settings.ai_input_micro_usd_per_mtok,
            settings.ai_output_micro_usd_per_mtok,
        )
        self._hmac_key = settings.payee_hmac_key.get_secret_value().encode("utf-8")
        # Page images are only read for scans, which only the real gateway can transcribe.
        self._store: ObjectStore | None = store
        if store is None and settings.ai_gateway != "rule_based":
            self._store = S3ObjectStore.from_settings(settings)

    async def handle(self, job: ClaimedJob) -> None:
        """Process one document.extract job."""
        version_id = _version_id(job)
        loaded = await self._load(job, version_id)
        if loaded is None:
            await self._record_provenance(job, version_id)
            return
        document_id, pages, buyer_state = loaded
        started = self._clock()
        outcome: ExtractionOutcome | None = None
        failure: str | None = None
        try:
            outcome = await self._extract(
                job, version_id, pages, self._budgeted(job.org_id, started)
            )
        except GatewayError as exc:
            if exc.retryable and job.attempts < job.max_attempts:
                raise
            failure = f"gateway_{exc.reason}"
        except BudgetExceededError:
            failure = "budget_exceeded"
        except ValidationError as exc:
            reason = exc.details.get("reason")
            failure = reason if isinstance(reason, str) else "extraction_rejected"
            if failure == "bad_model_output" and job.attempts < job.max_attempts:
                raise
        await self._persist(job, version_id, document_id, buyer_state, outcome, failure, started)
        await self._record_provenance(job, version_id)

    async def _extract(
        self,
        job: ClaimedJob,
        version_id: UUID,
        pages: list[PageWords],
        gateway: ModelGateway,
    ) -> ExtractionOutcome:
        """Text-layer extraction; a scan falls back to vision when the gateway can do it."""
        try:
            return await extract_invoice(
                gateway,
                model_id=self._settings.ai_extraction_model_id,
                price=self._price,
                pages=pages,
                max_output_tokens=self._settings.ai_extraction_max_output_tokens,
            )
        except ValidationError as exc:
            if exc.details.get("reason") != "no_text_layer" or not self._vision_enabled():
                raise
        return await self._extract_vision(job.org_id, version_id, gateway)

    def _vision_enabled(self) -> bool:
        return self._store is not None and self._settings.ai_gateway != "rule_based"

    async def _image_keys(self, org_id: UUID, version_id: UUID) -> list[str]:
        async with self._factory() as session:
            await set_tenant_context(session, org_id)
            rows = await documents_repo.get_pages(session, version_id)
            return [p.image_key for p in rows if p.image_key]

    async def _extract_vision(
        self, org_id: UUID, version_id: UUID, gateway: ModelGateway
    ) -> ExtractionOutcome:
        store = self._store
        if store is None:
            raise PermanentJobError("no object store for vision extraction")
        images: list[tuple[str, bytes]] = []
        for key in await self._image_keys(org_id, version_id):
            try:
                images.append(("image/png", await store.get(key)))
            except ObjectNotFoundError:
                raise PermanentJobError("page image missing") from None
        return await extract_invoice_vision(
            gateway,
            model_id=self._settings.ai_extraction_model_id,
            price=self._price,
            images=images,
            max_output_tokens=self._settings.ai_extraction_max_output_tokens,
        )

    async def _record_provenance(self, job: ClaimedJob, version_id: UUID) -> None:
        """Idempotent second transaction: evidence and claims for the stored invoice."""
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            await provenance_service.record_for_document_version(session, job.org_id, version_id)
            await guard_run.guard_document_version(session, job.org_id, version_id)
            await session.commit()

    def _budgeted(self, org_id: UUID, now: datetime) -> BudgetedGateway:
        since = datetime(now.year, now.month, 1, tzinfo=UTC)

        async def spent() -> int:
            async with self._factory() as session:
                await set_tenant_context(session, org_id)
                return await invoices_repo.monthly_spend_micro_usd(session, since)

        return BudgetedGateway(
            self._gateway,
            price=self._price,
            cap_micro_usd=self._settings.ai_monthly_budget_micro_usd,
            spent_micro_usd=spent,
        )

    def _strategy(self, outcome: ExtractionOutcome | None) -> str:
        if self._settings.ai_gateway == "rule_based":
            return "baseline_b1"
        return outcome.strategy if outcome is not None else "text_layer"

    async def _load(
        self,
        job: ClaimedJob,
        version_id: UUID,
    ) -> tuple[UUID, list[PageWords], str | None] | None:
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            version = await documents_repo.get_version(session, version_id)
            if version is None or version.status != "processed":
                raise PermanentJobError("document version not ready")
            document = await documents_repo.get_document(session, version.document_id)
            if document is None:
                raise PermanentJobError("document not found")
            if await invoices_repo.get_invoice_by_document(session, document.id) is not None:
                return None
            rows = await documents_repo.get_pages(session, version_id)
            pages = [words_from_json(p.page_no, p.text_words) for p in rows]
            org = await session.get(Organization, job.org_id)
            state = org.settings.get("state_code") if org is not None else None
            buyer = (
                state if isinstance(state, str) and len(state) == 2 and state.isdigit() else None
            )
            return document.id, pages, buyer

    async def _persist(
        self,
        job: ClaimedJob,
        version_id: UUID,
        document_id: UUID,
        buyer_state: str | None,
        outcome: ExtractionOutcome | None,
        failure: str | None,
        started: datetime,
    ) -> None:
        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            if await invoices_repo.get_invoice_by_document(session, document_id) is not None:
                return
            now = self._clock()
            if outcome is None or failure is not None:
                await self._persist_failure(
                    session, job, version_id, document_id, failure or "unknown", started, now
                )
            else:
                await self._persist_success(
                    session, job, version_id, document_id, buyer_state, outcome, started, now
                )
            await session.commit()

    async def _persist_failure(
        self,
        session: AsyncSession,
        job: ClaimedJob,
        version_id: UUID,
        document_id: UUID,
        reason: str,
        started: datetime,
        now: datetime,
    ) -> None:
        run = await invoices_repo.insert_extraction_run(
            session,
            org_id=job.org_id,
            document_version_id=version_id,
            schema_version=PROMPT_VERSION,
            strategy=self._strategy(None),
            result={"error": reason, "prompt_version": PROMPT_VERSION},
            risk_tier="REVIEW",
            status="failed",
            cost_micro_usd=0,
            started_at=started,
            finished_at=now,
        )
        invoice = await invoices_repo.create_invoice(
            session,
            org_id=job.org_id,
            vendor_id=None,
            po_id=None,
            number_norm=f"{UNKNOWN_PREFIX}{version_id.hex[:16]}",
            fiscal_year=fiscal_year_for(now.date()),
            status="EXTRACTION_REVIEW",
            source_document_id=document_id,
        )
        await append_audit_event(
            session,
            org_id=job.org_id,
            event_type="invoice.extraction_failed",
            actor_ref=AUDIT_ACTOR,
            subject_type="invoice",
            subject_id=invoice.id,
            payload={"run_id": str(run.id), "reason": reason},
            request_id=f"job:{job.job_id}",
            created_at=now,
        )
        logger.info("extraction failed document=%s reason=%s", document_id, reason)

    async def _persist_success(
        self,
        session: AsyncSession,
        job: ClaimedJob,
        version_id: UUID,
        document_id: UUID,
        buyer_state: str | None,
        outcome: ExtractionOutcome,
        started: datetime,
        now: datetime,
    ) -> None:
        data = outcome.data
        org_id = job.org_id
        issues: list[Issue] = list(outcome.parse_issues)

        vendor = None
        if data.vendor_gstin is not None:
            vendor = await invoices_repo.find_vendor_by_gstin(session, org_id, data.vendor_gstin)
        vendor_id = vendor.id if vendor is not None else None
        ctx = ValidationContext(
            today=now.date(),
            buyer_state_code=buyer_state,
            vendor_state_code=vendor.state_code if vendor is not None else None,
        )
        issues.extend(validate_invoice(data, ctx))
        if vendor is None:
            issues.append(Issue("unknown_vendor", "warning", "vendor", {}))
        elif vendor.status != "active":
            issues.append(Issue("vendor_not_active", "error", "vendor", {"status": vendor.status}))

        po_id: UUID | None = None
        if data.po_number is not None:
            po = await invoices_repo.find_po_by_number(session, org_id, data.po_number)
            if po is None:
                issues.append(Issue("unknown_po", "warning", "po_number", {}))
            else:
                po_id = po.id
                if vendor is not None and po.vendor_id != vendor.id:
                    issues.append(Issue("po_vendor_mismatch", "error", "po_number", {}))

        norm: str | None = None
        if data.invoice_number is not None:
            try:
                norm = normalize_invoice_number(data.invoice_number)
            except ValidationError:
                issues.append(
                    Issue(
                        "unparseable_field",
                        "error",
                        "invoice_number",
                        {"reason": "bad_invoice_number"},
                    )
                )
        invoice_day = data.invoice_date if data.invoice_date is not None else now.date()
        fiscal_year = fiscal_year_for(invoice_day)

        duplicate = None
        if norm is not None:
            duplicate = await invoices_repo.find_active_invoice(
                session,
                org_id=org_id,
                vendor_id=vendor_id,
                number_norm=norm,
                fiscal_year=fiscal_year,
            )
        if (
            duplicate is None
            and vendor_id is not None
            and data.grand_total is not None
            and data.invoice_date is not None
        ):
            similar = await invoices_repo.find_same_amount_invoice(
                session,
                org_id=org_id,
                vendor_id=vendor_id,
                grand_total_paise=data.grand_total.amount_paise,
                invoice_date=data.invoice_date,
            )
            if similar is not None:
                issues.append(Issue("possible_duplicate", "warning", "invoice", {}))

        risk = assess_risk(
            anchor_status=outcome.header_anchor_status(),
            issues=issues,
            duplicate=duplicate is not None,
        )
        if duplicate is not None:
            status = "DUPLICATE_BLOCKED"
            stored_norm = f"{norm}{DUPLICATE_MARKER}{version_id.hex[:8]}"
        else:
            status = "VALIDATING" if risk.tier == "AUTO" else "EXTRACTION_REVIEW"
            stored_norm = norm if norm is not None else f"{UNKNOWN_PREFIX}{version_id.hex[:16]}"

        strategy = self._strategy(outcome)
        run = await invoices_repo.insert_extraction_run(
            session,
            org_id=org_id,
            document_version_id=version_id,
            schema_version=outcome.prompt_version,
            strategy=strategy,
            result=_result_json(
                outcome,
                issues,
                risk,
                duplicate.id if duplicate is not None else None,
                strategy,
            ),
            risk_tier=risk.tier,
            status="succeeded",
            cost_micro_usd=outcome.cost_micro_usd,
            started_at=started,
            finished_at=now,
        )
        invoice = await invoices_repo.create_invoice(
            session,
            org_id=org_id,
            vendor_id=vendor_id,
            po_id=po_id,
            number_norm=stored_norm,
            fiscal_year=fiscal_year,
            status=status,
            source_document_id=document_id,
        )
        await invoices_repo.insert_version(
            session,
            invoice=invoice,
            run_id=run.id,
            values=self._version_values(data),
            lines=self._new_lines(data),
        )
        await append_audit_event(
            session,
            org_id=org_id,
            event_type="invoice.extracted",
            actor_ref=AUDIT_ACTOR,
            subject_type="invoice",
            subject_id=invoice.id,
            payload={
                "run_id": str(run.id),
                "status": status,
                "risk_tier": risk.tier,
                "reasons": list(risk.reasons),
                "cost_micro_usd": outcome.cost_micro_usd,
            },
            request_id=f"job:{job.job_id}",
            created_at=now,
        )
        logger.info("invoice extracted document=%s status=%s", document_id, status)

    def _version_values(self, data: InvoiceData) -> invoices_repo.VersionValues:
        return invoices_repo.VersionValues(
            invoice_date=data.invoice_date,
            due_date=data.due_date,
            currency=data.currency or "INR",
            taxable_paise=_paise(data.taxable_total),
            cgst_paise=_paise(data.cgst),
            sgst_paise=_paise(data.sgst),
            igst_paise=_paise(data.igst),
            grand_total_paise=_paise(data.grand_total),
            payee_account_hmac=_account_hmac(data.payee_account_number, self._hmac_key),
            payee_ifsc=_valid_ifsc(data.payee_ifsc),
        )

    def _new_lines(self, data: InvoiceData) -> list[invoices_repo.NewLine]:
        return [
            invoices_repo.NewLine(
                line_no=line.line_no,
                description=line.description,
                hsn_sac=line.hsn_sac,
                qty=line.qty if line.qty is not None else Decimal(0),
                unit_price_paise=(
                    _round_paise(line.unit_price * 100) if line.unit_price is not None else 0
                ),
                taxable_paise=_paise(line.taxable),
                tax_rate_bp=line.tax_rate_bp if line.tax_rate_bp is not None else 0,
            )
            for line in data.lines
        ]
