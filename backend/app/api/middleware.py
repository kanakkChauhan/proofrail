"""ASGI middleware: reject oversized uploads from the declared Content-Length."""

import json

from starlette.types import ASGIApp, Receive, Scope, Send

MULTIPART_OVERHEAD_BYTES = 1_048_576


class ContentLengthLimitMiddleware:
    """Reject POSTs under a path prefix whose declared body exceeds the limit.

    This stops honest oversized uploads before the body is parsed. A client that omits
    Content-Length is not covered; the reverse proxy must enforce a body limit as well.
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int, path_prefix: str) -> None:
        self._app = app
        self._max_bytes = max_bytes
        self._prefix = path_prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        guarded = (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and scope["path"].startswith(self._prefix)
        )
        if guarded:
            for name, value in scope["headers"]:
                if name != b"content-length":
                    continue
                try:
                    declared = int(value)
                except ValueError:
                    declared = -1
                if declared < 0:
                    await self._reject(send, 400, "VALIDATION_ERROR", "Invalid Content-Length.")
                    return
                if declared > self._max_bytes:
                    await self._reject(
                        send,
                        413,
                        "PAYLOAD_TOO_LARGE",
                        "Request body exceeds the size limit.",
                    )
                    return
        await self._app(scope, receive, send)

    @staticmethod
    async def _reject(send: Send, status: int, code: str, detail: str) -> None:
        body = json.dumps(
            {
                "type": f"urn:proofrail:error:{code.lower()}",
                "title": code,
                "status": status,
                "detail": detail,
                "code": code,
            }
        ).encode()
        headers = [
            (b"content-type", b"application/problem+json"),
            (b"content-length", str(len(body)).encode()),
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
