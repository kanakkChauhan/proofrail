"""Worker process entrypoint: `python -m app.workers.runner`."""

import asyncio
import logging
import os
import signal
import socket
from uuid import uuid4

from app.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.services.jobs import JobRunner

logger = logging.getLogger("proofrail.worker")


def make_worker_id() -> str:
    """Unique id for this worker process (host, pid, random suffix)."""
    return f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:6]}"


def register_handlers(runner: JobRunner) -> None:
    """Register job handlers. M2 Part D adds the document ingestion handler here."""


async def main() -> None:
    """Connect as proofrail_app and process jobs until SIGINT or SIGTERM."""
    settings = get_settings()
    engine = build_engine(settings.app_database_url.get_secret_value())
    runner = JobRunner(build_session_factory(engine), settings, make_worker_id())
    register_handlers(runner)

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
