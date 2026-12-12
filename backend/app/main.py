"""Proofrail FastAPI application entrypoint."""

from fastapi import FastAPI

app = FastAPI(title="Proofrail API", version="0.1.0")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe returning a static ok payload."""
    return {"status": "ok"}
