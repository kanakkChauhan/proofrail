"""M12 background job handlers for payment reconciliation and evidence-pack sealing."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.session import set_tenant_context
from app.domain.jobs import PermanentJobError
from app.erp.simulated import SimulatedErpClient
from app.services import ledger as ledger_svc
from app.services import payments as payments_svc
from app.services.jobs import ClaimedJob

PAYMENT_RECONCILE_JOB_KIND = "payment.reconcile"
LEDGER_SEAL_PACK_JOB_KIND = "ledger.seal_pack"


class PaymentReconcileJobHandler:
    """Reconcile stale SENT payment instructions for one tenant."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        erp_client: SimulatedErpClient | None = None,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._erp = erp_client if erp_client is not None else SimulatedErpClient()

    async def handle(self, job: ClaimedJob) -> None:
        """Run reconcile_stale_payments using tenant-scoped sessions."""
        raw_timeout = job.payload.get(
            "timeout_seconds", self._settings.payment_reconcile_timeout_seconds
        )
        if not isinstance(raw_timeout, int) or isinstance(raw_timeout, bool) or raw_timeout < 0:
            raise PermanentJobError("timeout_seconds must be a non-negative integer")
        async with self._factory() as session:
            await payments_svc.reconcile_stale_payments(
                session,
                job.org_id,
                erp_client=self._erp,
                timeout_seconds=raw_timeout,
                actor_ref="system:worker-reconcile",
                request_id=f"job:{job.job_id}",
            )


class LedgerSealPackJobHandler:
    """Seal an immutable SHA-256 evidence pack for one invoice in the background."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def handle(self, job: ClaimedJob) -> None:
        """Validate payload UUIDs and seal the evidence pack under tenant RLS."""
        raw_inv = job.payload.get("invoice_id")
        raw_actor = job.payload.get("actor_user_id")
        if not isinstance(raw_inv, str) or not isinstance(raw_actor, str):
            raise PermanentJobError("invoice_id and actor_user_id are required")
        try:
            invoice_id = UUID(raw_inv)
            actor_user_id = UUID(raw_actor)
        except ValueError as exc:
            raise PermanentJobError("invoice_id and actor_user_id must be valid UUIDs") from exc

        async with self._factory() as session:
            await set_tenant_context(session, job.org_id)
            await ledger_svc.seal_invoice_evidence_pack(
                session,
                job.org_id,
                invoice_id,
                actor_user_id=actor_user_id,
                actor_ref=f"user:{actor_user_id}",
                request_id=f"job:{job.job_id}",
            )
            await session.commit()
