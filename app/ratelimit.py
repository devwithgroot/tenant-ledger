"""Per-firm (tenant) fixed-window rate limit, in process memory.

Limits: state is per process (not shared across workers or hosts) and resets on restart.
A shared store such as Redis or a gateway limit would be needed for multi-instance deployments.
"""
import threading
import time


class TenantRateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0, clock=time.monotonic):
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.limit = limit
        self.window_seconds = window_seconds
        self.clock = clock
        self._lock = threading.Lock()  # sync endpoints run in a thread pool
        self._windows: dict[str, tuple[float, int]] = {}  # tenant -> (window start, count)

    def check(self, tenant_id: str) -> float | None:
        """Count one request. Return None if allowed, else seconds until the window resets."""
        with self._lock:
            now = self.clock()
            start, count = self._windows.get(tenant_id, (now, 0))
            if now - start >= self.window_seconds:
                start, count = now, 0
            if count >= self.limit:
                return self.window_seconds - (now - start)
            self._windows[tenant_id] = (start, count + 1)
            return None
