from __future__ import annotations

import logging
import time
import uuid


logger = logging.getLogger("api.request")


class RequestMetricsMiddleware:
    """Adds request id + basic latency/status instrumentation."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.perf_counter()
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        request.request_id = request_id
        response = self.get_response(request)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        response["X-Request-Id"] = request_id
        response["X-Response-Time-Ms"] = str(elapsed_ms)
        if request.path.startswith("/api/"):
            logger.info(
                "request method=%s path=%s status=%s latency_ms=%s request_id=%s",
                request.method,
                request.path,
                getattr(response, "status_code", 0),
                elapsed_ms,
                request_id,
            )
        return response
