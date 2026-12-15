"""Parent side of the rasterise sandbox: run the child with limits, validate what it wrote.

Invariants:
- The child is untrusted. Its manifest and error file are validated field by field; file
  names come from our own format string, never from the child; child text is never passed on.
- The child gets a minimal environment (no database URL, no S3 secret) and runs in its own
  process group, which is killed on timeout or cancellation.
- Not enforced here: network isolation (needs container-level controls).
"""

import asyncio
import json
import logging
import math
import os
import signal
import stat
import struct
import sys
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings
from app.domain.documents import DocumentKind, PixelWord
from app.domain.errors import ValidationError
from app.sandbox.limits import CPU_ENV, MAX_FILE_BYTES, MEMORY_ENV, SandboxLimits
from app.sandbox.protocol import (
    ERROR_NAME,
    EXIT_OK,
    EXIT_REJECTED,
    EXIT_UNREADABLE,
    INPUT_NAME,
    KNOWN_LIMITS,
    MANIFEST_NAME,
    MAX_ERROR_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_WORD_LENGTH,
    MAX_WORDS_PER_PAGE,
    PAGE_NAME_FORMAT,
)

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parents[2]

_REJECT_MESSAGES = {
    "no_pages": "Document has no pages.",
    "too_many_pages": "Document has too many pages.",
    "page_too_large": "Page is too large to render safely.",
    "bad_page_size": "Page size is invalid.",
    "unreadable": "Document could not be read.",
}


class SandboxError(Exception):
    """A sandbox failure that is not a document rejection. `reason` is safe to log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SandboxTimeoutError(SandboxError):
    """The child exceeded the wall-clock limit and was killed."""


class SandboxCrashError(SandboxError):
    """The child crashed, hit a resource limit, or produced output that failed validation."""


@dataclass(frozen=True)
class RasterPage:
    """One rendered page: a PNG in the sandbox work directory plus its text words."""

    page_no: int
    image_path: Path
    width_px: int
    height_px: int
    has_text: bool
    rotation: int
    words: list[PixelWord]


@dataclass(frozen=True)
class RasterResult:
    """Validated sandbox output. Files vanish when the rasterise() context exits."""

    pages: list[RasterPage]
    limits_applied: list[str]


def limits_from_settings(settings: Settings) -> SandboxLimits:
    """Build sandbox limits from application settings."""
    return SandboxLimits(
        wall_seconds=float(settings.sandbox_timeout_seconds),
        cpu_seconds=settings.sandbox_cpu_seconds,
        memory_mb=settings.sandbox_memory_mb,
        max_pages=settings.sandbox_max_pages,
        max_pixels=settings.sandbox_max_pixels,
        dpi=settings.sandbox_render_dpi,
    )


def _child_env(workdir: Path, limits: SandboxLimits) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(APP_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(workdir),
        CPU_ENV: str(limits.cpu_seconds),
        MEMORY_ENV: str(limits.memory_mb),
    }


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return


def _crash_reason(returncode: int) -> str:
    if returncode < 0:
        number = -returncode
        return "cpu_limit" if number == signal.SIGXCPU else f"signal_{number}"
    return f"exit_{returncode}"


async def run_child(args: Sequence[str], *, workdir: Path, limits: SandboxLimits) -> int:
    """Run `python -s <args>` with a clean environment, its own process group and a wall clock.

    Returns the exit code when it is 0, 3 (rejected) or 4 (unreadable); raises
    SandboxTimeoutError or SandboxCrashError otherwise. The child applies the other limits
    to itself (see app.sandbox.limits).
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-s",
        *args,
        cwd=str(workdir),
        env=_child_env(workdir, limits),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        code = await asyncio.wait_for(proc.wait(), timeout=limits.wall_seconds)
    except TimeoutError:
        _kill_group(proc.pid)
        await proc.wait()
        raise SandboxTimeoutError("wall_clock") from None
    except BaseException:
        _kill_group(proc.pid)
        await proc.wait()
        raise
    if code in (EXIT_OK, EXIT_REJECTED, EXIT_UNREADABLE):
        return code
    raise SandboxCrashError(_crash_reason(code))


def _bad(reason: str = "bad_manifest") -> SandboxCrashError:
    return SandboxCrashError(reason)


def _load_json(path: Path, max_bytes: int, reason: str) -> dict[str, Any]:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise _bad(reason)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise _bad(reason) from None
    if not isinstance(data, dict):
        raise _bad(reason)
    return data


def _png_size(path: Path) -> tuple[int, int]:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 24 <= info.st_size <= MAX_FILE_BYTES:
            raise _bad()
        with path.open("rb") as handle:
            head = handle.read(24)
    except OSError:
        raise _bad() from None
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise _bad()
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def _as_int(value: Any) -> int:
    """Return an exact int (bool and float rejected) or raise a sandbox crash error."""
    if type(value) is not int:
        raise _bad()
    return int(value)


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _parse_word(raw: Any) -> PixelWord:
    if not isinstance(raw, list) or len(raw) != 5:
        raise _bad()
    text, x0, y0, x1, y1 = raw
    if not isinstance(text, str) or not 0 < len(text) <= MAX_WORD_LENGTH:
        raise _bad()
    if not all(_is_number(v) for v in (x0, y0, x1, y1)):
        raise _bad()
    return PixelWord(text, float(x0), float(y0), float(x1), float(y1))


def _parse_page(raw: Any, index: int, work: Path, limits: SandboxLimits) -> RasterPage:
    if not isinstance(raw, dict):
        raise _bad()
    page_no = _as_int(raw.get("page_no"))
    width = _as_int(raw.get("width_px"))
    height = _as_int(raw.get("height_px"))
    rotation = _as_int(raw.get("rotation"))
    has_text = raw.get("has_text")
    words_raw = raw.get("words")
    if page_no != index + 1:
        raise _bad()
    if width <= 0 or height <= 0 or width * height > limits.max_pixels:
        raise _bad()
    if type(has_text) is not bool or rotation not in (0, 90, 180, 270):
        raise _bad()
    if not isinstance(words_raw, list) or len(words_raw) > MAX_WORDS_PER_PAGE:
        raise _bad()
    image_path = work / PAGE_NAME_FORMAT.format(page_no)
    if _png_size(image_path) != (width, height):
        raise _bad()
    return RasterPage(
        page_no=page_no,
        image_path=image_path,
        width_px=width,
        height_px=height,
        has_text=has_text,
        rotation=rotation,
        words=[_parse_word(w) for w in words_raw],
    )


def _read_result(work: Path, limits: SandboxLimits) -> RasterResult:
    data = _load_json(work / MANIFEST_NAME, MAX_MANIFEST_BYTES, "bad_manifest")
    count = _as_int(data.get("page_count"))
    pages_raw = data.get("pages")
    applied = data.get("limits_applied")
    if not 1 <= count <= limits.max_pages:
        raise _bad()
    if not isinstance(pages_raw, list) or len(pages_raw) != count:
        raise _bad()
    if not isinstance(applied, list):
        raise _bad()
    if not all(isinstance(a, str) and a in KNOWN_LIMITS for a in applied):
        raise _bad()
    pages = [_parse_page(raw, i, work, limits) for i, raw in enumerate(pages_raw)]
    return RasterResult(pages=pages, limits_applied=[str(a) for a in applied])


def _rejection(work: Path, limits: SandboxLimits) -> ValidationError:
    data = _load_json(work / ERROR_NAME, MAX_ERROR_BYTES, "bad_error_file")
    reason = data.get("reason")
    if not isinstance(reason, str) or reason not in _REJECT_MESSAGES:
        raise _bad("bad_error_file")
    details: dict[str, object] = {"reason": reason}
    if reason == "too_many_pages":
        details["max_pages"] = limits.max_pages
    if reason == "page_too_large":
        details["max_pixels"] = limits.max_pixels
    return ValidationError(_REJECT_MESSAGES[reason], details=details)


def _warn_if_limits_missing(applied: list[str]) -> None:
    expected = {"cpu"}
    if sys.platform.startswith("linux"):
        expected.add("address_space")
    missing = expected - set(applied)
    if missing:
        logger.warning("sandbox limits not applied: %s", sorted(missing))


@asynccontextmanager
async def rasterise(
    data: bytes,
    kind: DocumentKind,
    limits: SandboxLimits,
) -> AsyncIterator[RasterResult]:
    """Rasterise a document in the sandbox; the page files exist only inside the context.

    Raises ValidationError for rejected documents (too many pages, page too large,
    unreadable), SandboxTimeoutError or SandboxCrashError for sandbox failures.
    Never call this inside an open database transaction.
    """
    with tempfile.TemporaryDirectory(prefix="proofrail-sandbox-") as tmp:
        work = Path(tmp)
        await asyncio.to_thread((work / INPUT_NAME).write_bytes, data)
        code = await run_child(
            [
                "-m",
                "app.sandbox.child",
                str(work),
                kind,
                str(limits.dpi),
                str(limits.max_pages),
                str(limits.max_pixels),
            ],
            workdir=work,
            limits=limits,
        )
        if code != EXIT_OK:
            raise await asyncio.to_thread(_rejection, work, limits)
        result = await asyncio.to_thread(_read_result, work, limits)
        _warn_if_limits_missing(result.limits_applied)
        yield result
