"""
Request logging middleware — logs method, path, status code, and response time.
Useful for debugging during assessment review and monitoring in production.
"""
import logging
import time

logger = logging.getLogger("trucking_eld.requests")


class RequestLoggingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        duration_ms = (time.monotonic() - start) * 1000
        logger.info(
            "%s %s → %s  (%.1f ms)",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
        )
        return response
