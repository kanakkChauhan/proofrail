"""Resource limits for the rasterise sandbox. Stdlib only: the child applies them first."""

import os
import sys
from dataclasses import dataclass

CPU_ENV = "PROOFRAIL_SANDBOX_CPU_SECONDS"
MEMORY_ENV = "PROOFRAIL_SANDBOX_MEMORY_MB"

OPEN_FILES_LIMIT = 64
MAX_FILE_BYTES = 256 * 1024 * 1024
CPU_HARD_GRACE_SECONDS = 5


@dataclass(frozen=True)
class SandboxLimits:
    """Limits for one sandboxed run."""

    wall_seconds: float
    cpu_seconds: int
    memory_mb: int
    max_pages: int
    max_pixels: int
    dpi: int


def apply_process_limits(cpu_seconds: int, memory_mb: int) -> list[str]:
    """Apply resource limits to the current process; return the names that took effect.

    CPU, core size, open files and file size are applied on every POSIX system. The
    address-space limit is applied only on Linux because macOS does not enforce RLIMIT_AS.
    Python ignores SIGXFSZ, so an oversized write fails with an OSError rather than a signal.
    """
    import resource

    applied: list[str] = []

    def apply(name: str, which: int, soft: int, hard: int) -> None:
        try:
            resource.setrlimit(which, (soft, hard))
        except (ValueError, OSError):
            return
        applied.append(name)

    apply("cpu", resource.RLIMIT_CPU, cpu_seconds, cpu_seconds + CPU_HARD_GRACE_SECONDS)
    apply("core", resource.RLIMIT_CORE, 0, 0)
    apply("open_files", resource.RLIMIT_NOFILE, OPEN_FILES_LIMIT, OPEN_FILES_LIMIT)
    apply("file_size", resource.RLIMIT_FSIZE, MAX_FILE_BYTES, MAX_FILE_BYTES)
    if sys.platform.startswith("linux"):
        limit = memory_mb * 1024 * 1024
        apply("address_space", resource.RLIMIT_AS, limit, limit)
    return applied


def apply_limits_from_env() -> list[str]:
    """Apply the limits the parent passed through the environment."""
    return apply_process_limits(int(os.environ[CPU_ENV]), int(os.environ[MEMORY_ENV]))
