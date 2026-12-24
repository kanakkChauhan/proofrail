"""Worker process entrypoint: `python -m app.workers.runner`."""

import asyncio
import logging
import os
import signal
import socket
from uuid import uuid4

from app.ai.factory import build_gateway
from app.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.domain.documents import EXTRACT_JOB_KIND, INGEST_JOB_KIND
from app.services.extract import InvoiceExtractor
from app.services.ingest import DocumentIngestor
from app.services.jobs import JobRunner
from app.storage.object_store import S3ObjectStore
from app.workers.jobs.maintenance import (
    LEDGER_SEAL_PACK_JOB_KIND,
    PAYMENT_RECONCILE_JOB_KIND,
    LedgerSealPackJobHandler,
    PaymentReconcileJobHandler,
)

logger = logging.getLogger("proofrail.worker")


def make_worker_id() -> str:
    """Unique id for this worker process (host, pid, random suffix)."""
    return f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:6]}"


def register_handlers(
    runner: JobRunner,
    ingestor: DocumentIngestor,
    extractor: InvoiceExtractor,
    payment_reconciler: PaymentReconcileJobHandler | None = None,
    ledger_sealer: LedgerSealPackJobHandler | None = None,
) -> None:
    """Register the job handlers this worker can process."""
    runner.register(INGEST_JOB_KIND, ingestor.handle)
    runner.register(EXTRACT_JOB_KIND, extractor.handle)
    if payment_reconciler is not None:
        runner.register(PAYMENT_RECONCILE_JOB_KIND, payment_reconciler.handle)
    if ledger_sealer is not None:
        runner.register(LEDGER_SEAL_PACK_JOB_KIND, ledger_sealer.handle)


async def main() -> None:
    """Connect as proofrail_app and process jobs until SIGINT or SIGTERM."""
    settings = get_settings()
    engine = build_engine(settings.app_database_url.get_secret_value())
    factory = build_session_factory(engine)
    runner = JobRunner(factory, settings, make_worker_id())
    store = S3ObjectStore.from_settings(settings)
    register_handlers(
        runner,
        DocumentIngestor(factory, settings, store),
        InvoiceExtractor(factory, settings, build_gateway(settings)),
        PaymentReconcileJobHandler(factory, settings),
        LedgerSealPackJobHandler(factory),
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    logger.info("worker started")
    try:
        await runner.run_forever(stop)
    finally:
        await engine.dispose()
        logger.info("worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
