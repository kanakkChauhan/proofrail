"""Subprocess used by the crash-recovery test: claims one job, then hangs until killed."""

import asyncio
import os
import sys

from app.config import get_settings
from app.db.session import build_engine, build_session_factory
from app.services.jobs import ClaimedJob, JobRunner


async def main(kind: str) -> None:
    settings = get_settings()
    engine = build_engine(settings.app_database_url.get_secret_value())
    runner = JobRunner(
        build_session_factory(engine),
        settings,
        worker_id=f"crash-helper-{os.getpid()}",
    )

    async def hang(job: ClaimedJob) -> None:
        print(f"CLAIMED {job.job_id}", flush=True)
        await asyncio.sleep(3600)

    runner.register(kind, hang)
    await runner.run_once()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
