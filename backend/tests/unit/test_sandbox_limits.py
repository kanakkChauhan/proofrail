"""The sandbox applies its limits: real subprocesses, no database or network."""

import asyncio
import json
import os
import sys
import textwrap
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.sandbox.limits import CPU_ENV, MEMORY_ENV, SandboxLimits
from app.sandbox.rasterise import SandboxCrashError, SandboxTimeoutError, run_child

BASE = SandboxLimits(
    wall_seconds=15,
    cpu_seconds=2,
    memory_mb=512,
    max_pages=30,
    max_pixels=25_000_000,
    dpi=150,
)
PRELUDE = (
    "from app.sandbox.limits import apply_limits_from_env\napplied = apply_limits_from_env()\n"
)


async def _run(tmp_path: Path, body: str, **overrides: Any) -> int:
    script = tmp_path / "child_script.py"
    script.write_text(PRELUDE + textwrap.dedent(body), encoding="utf-8")
    return await run_child([str(script)], workdir=tmp_path, limits=replace(BASE, **overrides))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_clean_run_reports_the_limits_that_took_effect(tmp_path: Path) -> None:
    code = await _run(
        tmp_path,
        """
        import json, pathlib
        pathlib.Path("applied.json").write_text(json.dumps(applied))
        """,
    )
    assert code == 0
    applied = set(json.loads((tmp_path / "applied.json").read_text()))
    assert {"cpu", "core", "open_files", "file_size"} <= applied
    if sys.platform.startswith("linux"):
        assert "address_space" in applied


async def test_child_environment_is_scrubbed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("S3_SECRET_KEY", "canary")
    monkeypatch.setenv("APP_DATABASE_URL", "canary")
    await _run(
        tmp_path,
        """
        import json, os, pathlib
        pathlib.Path("env.json").write_text(json.dumps(sorted(os.environ)))
        """,
    )
    keys = set(json.loads((tmp_path / "env.json").read_text()))
    assert "S3_SECRET_KEY" not in keys
    assert "APP_DATABASE_URL" not in keys
    assert {CPU_ENV, MEMORY_ENV} <= keys


@pytest.mark.parametrize("exit_code", [0, 3, 4])
async def test_protocol_exit_codes_are_returned(tmp_path: Path, exit_code: int) -> None:
    assert await _run(tmp_path, f"import sys\nsys.exit({exit_code})\n") == exit_code


async def test_other_exit_codes_are_crashes(tmp_path: Path) -> None:
    with pytest.raises(SandboxCrashError) as excinfo:
        await _run(tmp_path, "import sys\nsys.exit(7)\n")
    assert excinfo.value.reason == "exit_7"


async def test_wall_clock_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    started = time.monotonic()
    with pytest.raises(SandboxTimeoutError):
        await _run(
            tmp_path,
            """
            import pathlib, subprocess, sys, time
            grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            pathlib.Path("grandchild.pid").write_text(str(grandchild.pid))
            time.sleep(60)
            """,
            wall_seconds=4,
        )
    assert time.monotonic() - started < 15
    pid = int((tmp_path / "grandchild.pid").read_text())
    for _ in range(50):
        if not _alive(pid):
            break
        await asyncio.sleep(0.1)
    assert not _alive(pid)


async def test_cpu_limit_stops_a_busy_loop(tmp_path: Path) -> None:
    with pytest.raises(SandboxCrashError) as excinfo:
        await _run(tmp_path, "while True:\n    pass\n", cpu_seconds=1, wall_seconds=30)
    assert excinfo.value.reason == "cpu_limit"


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="RLIMIT_AS is not enforced on macOS",
)
async def test_memory_limit_stops_a_memory_hog(tmp_path: Path) -> None:
    with pytest.raises(SandboxCrashError) as excinfo:
        await _run(tmp_path, "blob = bytearray(1024 * 1024 * 1024)\n", memory_mb=256)
    assert excinfo.value.reason == "exit_1"


async def test_a_crashing_child_is_reported_as_a_signal(tmp_path: Path) -> None:
    with pytest.raises(SandboxCrashError) as excinfo:
        await _run(tmp_path, "import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)\n")
    assert excinfo.value.reason == "signal_11"
