"""Unit tests for M8 request metrics and observability ASGI middleware."""

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.observability import (
    RequestMetrics,
    RequestObservabilityMiddleware,
    normalize_route_path,
)


def test_metrics_normalize_uuids_and_compute_percentiles() -> None:
    sample_id = uuid4()
    assert normalize_route_path(f"/api/v1/invoices/{sample_id}/guard") == (
        "/api/v1/invoices/:id/guard"
    )

    metrics = RequestMetrics()
    for ms in (5.0, 10.0, 20.0, 40.0, 100.0):
        metrics.record(
            method="GET",
            path=f"/api/v1/invoices/{uuid4()}",
            status_code=200,
            latency_ms=ms,
        )
    metrics.record(method="POST", path="/api/v1/invoices", status_code=503, latency_ms=12.0)

    snap = metrics.snapshot()
    assert snap.total_requests == 6
    assert snap.error_5xx_count == 1
    assert snap.by_status_class == {"2xx": 5, "5xx": 1}
    assert snap.by_route["GET /api/v1/invoices/:id"] == 5
    assert snap.max_latency_ms == 100.0
    assert snap.p95_latency_ms >= 40.0


def test_observability_middleware_sets_request_id_and_records_metrics() -> None:
    app = FastAPI()
    metrics = RequestMetrics()
    app.add_middleware(RequestObservabilityMiddleware, metrics=metrics)

    @app.get("/ping")
    def ping() -> dict[str, str]:
        return {"ok": "yes"}

    client = TestClient(app)
    r1 = client.get("/ping")
    assert r1.status_code == 200
    assert r1.headers.get("x-request-id")

    r2 = client.get("/ping", headers={"X-Request-Id": "req-custom-42"})
    assert r2.status_code == 200
    assert r2.headers.get("x-request-id") == "req-custom-42"

    snap = metrics.snapshot()
    assert snap.total_requests == 2
    assert snap.by_route["GET /ping"] == 2
