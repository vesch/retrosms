"""Rate limiting.

Two things are being defended against: an alert loop that would send hundreds
of messages, and the bill that follows it. A per-client hourly allowance keeps
one misbehaving client from spending everyone's budget; a global hourly and
daily cap bounds the damage when several misbehave at once.
"""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindow:
    """Counts events in the trailing ``window`` seconds.

    Not thread-safe on its own: :class:`Limiter` holds one lock across all of
    its windows, so that a request either consumes every budget or none.
    """

    def __init__(self, limit: int, window: float):
        self.limit = int(limit)
        self.window = float(window)
        self._events: deque[float] = deque()

    def _prune(self, now: float) -> None:
        horizon = now - self.window
        while self._events and self._events[0] <= horizon:
            self._events.popleft()

    def has_room(self, now: float) -> bool:
        self._prune(now)
        return len(self._events) < self.limit

    def record(self, now: float) -> None:
        self._events.append(now)

    def used(self, now: float) -> int:
        self._prune(now)
        return len(self._events)

    def release(self, count: int) -> None:
        """Give back the most recent ``count`` events."""
        for _ in range(count):
            if not self._events:
                return
            self._events.pop()


class Limiter:
    """Per-client and global allowances, consumed atomically."""

    def __init__(self, config):
        self._lock = threading.Lock()
        self._global_hour = SlidingWindow(config.max_per_hour, 3600)
        self._global_day = SlidingWindow(config.max_per_day, 86400)
        self._per_client = {
            client.name: SlidingWindow(client.max_per_hour, 3600)
            for client in config.clients
        }

    def check(self, client, count: int = 1, now: float | None = None) -> str | None:
        """Consume ``count`` from every budget, or none of them.

        Returns ``None`` when the send may proceed, otherwise the name of the
        budget that refused it, which the caller reports and counts.
        """
        now = time.monotonic() if now is None else now
        if client.name not in self._per_client:
            # Fail closed. Unreachable while the Limiter and the Client come
            # from one Config, but an unknown client silently getting no limit
            # at all would be the wrong way to be wrong.
            return "unknown_client"

        with self._lock:
            windows = self._windows(client)
            for name, window in windows:
                if window.used(now) + count > window.limit:
                    return name
            for _, window in windows:
                for _ in range(count):
                    window.record(now)
        return None

    def refund(self, client, count: int = 1) -> None:
        """Return budget spent on a send that never left the modem.

        Without this, an hour of retries against a dead modem exhausts the
        daily cap, and then the first message that *could* have gone out meets
        a 429 — which Alertmanager does not retry, so that alert is lost.
        """
        if client.name not in self._per_client:
            return
        with self._lock:
            for _, window in self._windows(client):
                window.release(count)

    def _windows(self, client) -> list[tuple[str, SlidingWindow]]:
        return [
            ("client", self._per_client[client.name]),
            ("global_hour", self._global_hour),
            ("global_day", self._global_day),
        ]
