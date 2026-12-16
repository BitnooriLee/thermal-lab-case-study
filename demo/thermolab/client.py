"""RunFollower: follows a run over the WebSocket and survives disconnects.

On every (re)connect it first fetches missed events over REST using the last
seen sequence number, merges them de-duplicated by sequence, then resumes the
live stream from that number. Reconnects use exponential backoff with jitter
and no small attempt limit while the run is active. The web page implements
the same algorithm in JavaScript.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Callable
from typing import Any

import httpx
import websockets

TERMINAL_EVENTS = ("run_completed", "run_failed", "run_cancelled")


class RunFollower:
    def __init__(
        self,
        base_url: str,
        run_id: str,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        backoff_base_s: float = 0.2,
        backoff_max_s: float = 5.0,
        max_attempts: int = 1000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.run_id = run_id
        self.on_event = on_event
        self.backoff_base_s = backoff_base_s
        self.backoff_max_s = backoff_max_s
        self.max_attempts = max_attempts
        self.events: dict[int, dict[str, Any]] = {}
        self.received = 0  # frames + REST items seen, including duplicates
        self.reconnects = 0
        self.drop_after: int | None = None  # test hook: abort the socket after N live events
        self.done = False

    @property
    def last_seq(self) -> int:
        return max(self.events, default=0)

    def _merge(self, ev: dict[str, Any]) -> None:
        self.received += 1
        seq = int(ev["seq"])
        if seq in self.events:
            return
        self.events[seq] = ev
        if self.on_event is not None:
            self.on_event(ev)
        if ev["type"] in TERMINAL_EVENTS:
            self.done = True

    async def _catch_up(self, http: httpx.AsyncClient) -> None:
        r = await http.get(f"{self.base_url}/api/runs/{self.run_id}/events", params={"after": self.last_seq})
        r.raise_for_status()
        for ev in r.json():
            self._merge(ev)

    async def _stream(self) -> None:
        ws_url = self.base_url.replace("http", "ws", 1) + f"/ws/runs/{self.run_id}?after={self.last_seq}"
        live = 0
        async with websockets.connect(ws_url) as ws:
            async for raw in ws:
                msg = json.loads(raw)
                if msg["kind"] == "event":
                    msg.pop("kind")
                    self._merge(msg)
                    live += 1
                    if self.drop_after is not None and live >= self.drop_after:
                        self.drop_after = None
                        ws.transport.abort()  # simulate a network drop, no close handshake
                        raise ConnectionError("forced drop")
                elif msg["kind"] == "state":
                    self.done = True
                    return

    async def follow(self) -> dict[str, Any]:
        """Follow until the run ends. Returns the final run snapshot."""
        attempt = 0
        async with httpx.AsyncClient(timeout=10.0) as http:
            while True:
                try:
                    await self._catch_up(http)
                    if self.done:
                        break
                    await self._stream()
                    if self.done:
                        await self._catch_up(http)
                        break
                    attempt = 0
                except (OSError, ConnectionError, websockets.ConnectionClosed, httpx.HTTPError):
                    pass
                attempt += 1
                self.reconnects += 1
                if attempt > self.max_attempts:
                    raise RuntimeError("gave up reconnecting")
                delay = min(self.backoff_max_s, self.backoff_base_s * 2 ** min(attempt, 10))
                await asyncio.sleep(delay * random.uniform(0.5, 1.0))
            r = await http.get(f"{self.base_url}/api/runs/{self.run_id}")
            r.raise_for_status()
            return r.json()  # type: ignore[no-any-return]
