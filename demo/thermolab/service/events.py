"""Event bus: assign a sequence number, persist, then fan out to WebSocket queues."""

from __future__ import annotations

import asyncio
from typing import Any

from .storage import Storage

TERMINAL_EVENTS = ("run_completed", "run_failed", "run_cancelled")
QUEUE_SIZE = 10000


class EventBus:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_SIZE)
        self._subs.setdefault(run_id, set()).add(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subs.get(run_id)
        if subs:
            subs.discard(q)
            if not subs:
                del self._subs[run_id]

    def subscriber_count(self, run_id: str) -> int:
        return len(self._subs.get(run_id, ()))

    async def publish(
        self, run_id: str, type_: str, phase: str, progress: float, message: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ev = self.storage.append_event(
            run_id, {"type": type_, "phase": phase, "progress": progress, "message": message, "data": data}
        )
        if type_ != "samples":
            self.storage.update_snapshot(run_id, phase=phase, progress=progress, message=message)
        for q in list(self._subs.get(run_id, ())):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # a client that stopped reading: drop it
                self.unsubscribe(run_id, q)
        return ev
