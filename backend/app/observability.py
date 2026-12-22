"""Structured request logging, X-Request-Id propagation, and in-process metrics (M8, D-020)."""

import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Any
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("proofrail.http")

_UUID_SEGMENT_RE = re.compile(
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)"
)
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
MAX_LATENCY_SAMPLES = 512


def normalize_route_path(path: str) -> str:
    """Replace UUID path segments with :id so metrics stay low-cardinality."""
    return _UUID_SEGMENT_RE.sub("/:id", path)


@dataclass(frozen=True)
class MetricsSnapshot:
    """Point-in-time snapshot of API request telemetry."""

    total_requests: int
    error_5xx_count: int
    by_status_class: dict[str, int]
    by_route: dict[str, int]
    avg_latency_ms: float
    p95_latency_ms: float
    max_latency_ms: float


class RequestMetrics:
    """Thread-safe bounded in-process HTTP telemetry collector (zero external deps)."""

    def __init__(self, max_samples: int = MAX_LATENCY_SAMPLES) -> None:
        self._lock = Lock()
        self._total = 0
        self._errors_5xx = 0
        self._by_status_class: dict[str, int] = {}
        self._by_route: dict[str, int] = {}
        self._latencies: deque[float] = deque(maxlen=max_samples)

    def record(self, *, method: str, path: str, status_code: int, latency_ms: float) -> None:
        """Record one completed HTTP response."""
        status_class = f"{status_code // 100}xx"
        route_key = f"{method.upper()} {normalize_route_path(path)}"
        bounded_ms = max(0.0, latency_ms)
        with self._lock:
            self._total += 1
            if status_code >= 500:
                self._errors_5xx += 1
            self._by_status_class[status_class] = self._by_status_class.get(status_class, 0) + 1
            self._by_route[route_key] = self._by_route.get(route_key, 0) + 1
            self._latencies.append(bounded_ms)

    def snapshot(self) -> MetricsSnapshot:
        """Return an immutable summary of collected metrics."""
        with self._lock:
            samples = sorted(self._latencies)
            total = self._total
            err_5xx = self._errors_5xx
            by_status = dict(self._by_status_class)
            by_route = dict(self._by_route)
        if not samples:
            avg_ms = 0.0
            p95_ms = 0.0
            max_ms = 0.0
        else:
            avg_ms = round(sum(samples) / len(samples), 2)
            p95_idx = min(len(samples) - 1, int(0.95 * (len(samples) - 1)))
            p95_ms = round(samples[p95_idx], 2)
            max_ms = round(samples[-1], 2)
        return MetricsSnapshot(
            total_requests=total,
            error_5xx_count=err_5xx,
            by_status_class=by_status,
            by_route=by_route,
            avg_latency_ms=avg_ms,
            p95_latency_ms=p95_ms,
            max_latency_ms=max_ms,
        )


def _extract_or_create_request_id(scope: Scope) -> str:
    for raw_name, raw_val in scope.get("headers", ()):
        if isinstance(raw_name, bytes) and isinstance(raw_val, bytes):
            if raw_name.lower() == b"x-request-id":
                candidate = raw_val.decode("latin-1", errors="ignore").strip()
                if _SAFE_REQUEST_ID_RE.match(candidate):
                    return candidate
    return uuid4().hex


class RequestObservabilityMiddleware:
    """Pure ASGI middleware for X-Request-Id, latency timing, and structured JSON logs.

    Invariant: never logs request/response bodies, cookies, CSRF tokens, or auth headers.
    """

    def __init__(self, app: ASGIApp, metrics: RequestMetrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_id = _extract_or_create_request_id(scope)
        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", "/"))
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", ()))
                has_req_id = any(k.lower() == b"x-request-id" for k, _ in headers)
                if not has_req_id:
                    headers.append((b"x-request-id", req_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            latency_ms = (time.perf_counter() - start) * 1000.0
            self.metrics.record(
                method=method,
                path=path,
                status_code=status_code,
                latency_ms=latency_ms,
            )
            log_record: dict[str, Any] = {
                "event": "http.request",
                "request_id": req_id,
                "method": method,
                "path": normalize_route_path(path),
                "status_code": status_code,
                "latency_ms": round(latency_ms, 2),
            }
            logger.info(json.dumps(log_record, sort_keys=True))
