"""In-memory diagnostics and duplicate suppression. Never retain URLs or bodies."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from time import monotonic

import aiohttp

from .cloud import CloudError


class CloudHealth:
    def __init__(self):
        self.requests = 0
        self.errors = Counter()
        self.last_error = None
        self.last_success = None
        self.last_poll_ok = None
        self.polls_failed = 0
        self.listeners = set()
        self.pending = set()
        self.cooldown = {}
        self.blocked = 0
        self.mqtt = "off"

    def notify(self):
        for listener in tuple(self.listeners):
            listener()

    def trace_config(self):
        trace = aiohttp.TraceConfig()
        trace.on_request_start.append(self._start)
        trace.on_request_end.append(self._end)
        trace.on_request_exception.append(self._exception)
        return trace

    async def _start(self, session, context, params):
        self.requests += 1

    async def _end(self, session, context, params):
        if params.response.status >= 400:
            self.failure(f"HTTP {params.response.status}")
        else:
            self.notify()

    async def _exception(self, session, context, params):
        self.failure("transport")

    def failure(self, reason):
        self.errors[reason] += 1
        self.last_error = datetime.now(timezone.utc)
        self.notify()

    def record_poll(self, success):
        self.last_poll_ok = success
        if success:
            self.last_success = datetime.now(timezone.utc)
        else:
            self.polls_failed += 1
        self.notify()

    @contextmanager
    def guard(self, key):
        # Reserve before the first await. A timeout may still mean the server acted.
        if key in self.pending or monotonic() < self.cooldown.get(key, 0):
            self.blocked += 1
            self.notify()
            raise CloudError("duplicate_action")
        self.pending.add(key)
        try:
            yield
        finally:
            self.pending.discard(key)
            self.cooldown[key] = monotonic() + 10

    def snapshot(self):
        return {
            "requests": self.requests,
            "request_errors": dict(self.errors),
            "last_error": self.last_error.isoformat() if self.last_error else None,
            "last_full_success": self.last_success.isoformat() if self.last_success else None,
            "last_full_poll_ok": self.last_poll_ok,
            "failed_polls": self.polls_failed,
            "blocked_duplicates": self.blocked,
            "mqtt": self.mqtt,
        }
