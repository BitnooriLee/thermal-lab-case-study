"""The whole service: FastAPI + pipeline + simulated instrument + SQLite/run folder,
exercised over real HTTP and WebSocket connections on a live uvicorn server."""

from __future__ import annotations

import asyncio
import json
import socket
import statistics
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from fastapi.testclient import TestClient

from thermolab.client import RunFollower
from thermolab.service.app import WS_UNKNOWN_RUN, create_app

FAST_RUN = {"preset": "glass", "precision_iterations": 3, "time_compression": 0, "seed": 5}


class Live:
    def __init__(self, app: Any, url: str, data: Path) -> None:
        self.app, self.url, self.data = app, url, data

    def post(self, path: str, body: Any = None) -> httpx.Response:
        return httpx.post(self.url + path, json=body, timeout=10)

    def get(self, path: str, **params: Any) -> httpx.Response:
        return httpx.get(self.url + path, params=params, timeout=10)

    def start(self, **body: Any) -> str:
        r = self.post("/api/runs", {**FAST_RUN, **body})
        assert r.status_code == 201, r.text
        return str(r.json()["run_id"])

    def wait(self, run_id: str, timeout: float = 60.0) -> dict[str, Any]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            run = self.get(f"/api/runs/{run_id}").json()
            if run["status"] != "running":
                return run  # type: ignore[no-any-return]
            time.sleep(0.05)
        raise TimeoutError(run_id)

    @property
    def manager(self) -> Any:
        return self.app.state.manager


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Live]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(tmp_path, keepalive_s=0.2)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield Live(app, f"http://127.0.0.1:{port}", tmp_path)
    server.should_exit = True
    thread.join(10)


def follow(live: Live, run_id: str, drop_after: int | None = None) -> RunFollower:
    f = RunFollower(live.url, run_id, backoff_base_s=0.05)
    f.drop_after = drop_after
    asyncio.run(f.follow())
    return f


# ---- full run over REST + WebSocket ---------------------------------------------
def test_run_over_rest_and_websocket_to_completion(live: Live) -> None:
    rid = live.start()
    f = follow(live, rid)
    run = live.get(f"/api/runs/{rid}").json()
    assert run["status"] == "completed" and run["simulated"] is True
    res = run["result"]
    assert abs(res["relative_error"]) < 0.03
    assert res["repeatability"]["n"] == 3
    # events: what the client saw == what was stored, monotonic and unique
    stored = live.get(f"/api/runs/{rid}/events").json()
    seqs = [e["seq"] for e in stored]
    assert seqs == list(range(1, len(seqs) + 1))
    assert sorted(f.events) == seqs
    assert stored[-1]["type"] == "run_completed"
    # run folder
    folder = live.data / "runs" / rid
    for name in ("request.json", "events.jsonl", "transients.jsonl", "result.json", "run.json"):
        assert (folder / name).exists(), name
    assert len((folder / "events.jsonl").read_text().splitlines()) == len(seqs)
    bundle = json.loads((folder / "run.json").read_text())
    assert {len(it["times"]) for it in bundle["iterations"]} == {200}


def test_websocket_drop_mid_run_ends_with_every_event_exactly_once(live: Live) -> None:
    rid = live.start(time_compression=3000)
    f = follow(live, rid, drop_after=25)
    stored = [e["seq"] for e in live.get(f"/api/runs/{rid}/events").json()]
    assert f.reconnects >= 1
    assert sorted(f.events) == stored == list(range(1, len(stored) + 1))
    assert f.events[stored[-1]]["type"] in ("run_completed",)


def test_late_client_gets_terminal_state_at_once(live: Live) -> None:
    rid = live.start()
    last = live.wait(rid)["last_seq"]

    async def go() -> list[dict[str, Any]]:
        async with websockets.connect(live.url.replace("http", "ws") + f"/ws/runs/{rid}?after={last}") as ws:
            return [json.loads(m) async for m in ws]

    msgs = asyncio.run(go())
    assert [m["kind"] for m in msgs] == ["state"]
    assert msgs[0]["run"]["status"] == "completed"


def test_unknown_run_closes_with_application_code(live: Live) -> None:
    async def go() -> int | None:
        async with websockets.connect(live.url.replace("http", "ws") + "/ws/runs/nope") as ws:
            try:
                await ws.recv()
            except websockets.ConnectionClosed as exc:
                return exc.rcvd.code if exc.rcvd else None
        return None

    assert asyncio.run(go()) == WS_UNKNOWN_RUN
    assert live.get("/api/runs/nope").status_code == 404


def test_keepalive_pings_arrive(live: Live) -> None:
    rid = live.start(preset="pmma", time_compression=20)  # slow run

    async def go() -> list[str]:
        kinds: list[str] = []
        async with websockets.connect(live.url.replace("http", "ws") + f"/ws/runs/{rid}") as ws:
            end = time.monotonic() + 0.8
            while time.monotonic() < end:
                kinds.append(json.loads(await asyncio.wait_for(ws.recv(), 1.0))["kind"])
        return kinds

    assert "ping" in asyncio.run(go())
    live.post(f"/api/runs/{rid}/stop")
    live.wait(rid)


# ---- concurrency ----------------------------------------------------------------
def test_health_responsive_and_second_start_refused_during_a_run(live: Live) -> None:
    rid = live.start(preset="pmma", time_compression=200)
    latencies = []
    for _ in range(15):
        t0 = time.monotonic()
        h = live.get("/api/health").json()
        latencies.append(time.monotonic() - t0)
        assert h == {"service": "ok", "driver": "busy", "active_run": rid}
        time.sleep(0.03)
    # What matters: the event loop stays free while the worker thread runs the measurement.
    # A blocked loop would stall every request for a whole transient or analysis, so the
    # typical (median) latency would grow too. Shared CI runners can pause a single request
    # for a fraction of a second, so the max only has a generous bound.
    assert statistics.median(latencies) < 0.1
    assert max(latencies) < 2.0
    second = live.post("/api/runs", FAST_RUN)
    assert second.status_code == 409
    live.post(f"/api/runs/{rid}/stop")
    live.wait(rid)
    assert live.get("/api/health").json()["driver"] == "idle"


def test_stop_over_rest_during_a_transient(live: Live) -> None:
    rid = live.start(preset="pmma", time_compression=40)
    while not any(e["type"] == "samples" for e in live.get(f"/api/runs/{rid}/events").json()):
        time.sleep(0.02)
    assert live.manager.active.driver.heater_on
    t0 = time.monotonic()
    assert live.post(f"/api/runs/{rid}/stop").json() == {"stopping": True}
    run = live.wait(rid)
    assert time.monotonic() - t0 < 1.5
    assert run["status"] == "cancelled"
    assert not live.manager.last.driver.heater_on
    assert live.get(f"/api/runs/{rid}/events").json()[-1]["type"] == "run_cancelled"


# ---- safety and faults end to end --------------------------------------------------
def test_safety_stop_end_to_end(live: Live) -> None:
    rid = live.start(preset="brass", settings_overrides={"power_ceiling_w": 1.0})
    run = live.wait(rid)
    assert run["status"] == "failed"
    err = run["error"]
    assert err["code"] == "power_ceiling" and err["category"] == "safety" and err["action"]
    assert not live.manager.last.driver.heater_on


def test_injected_disconnect_is_recovered_end_to_end(live: Live) -> None:
    rid = live.start(faults={"on_acquisitions": {"disconnect": [2]}})
    run = live.wait(rid)
    assert run["status"] == "completed"
    types = [e["type"] for e in live.get(f"/api/runs/{rid}/events").json()]
    assert "transient_unusable" in types


def test_invalid_requests_are_rejected(live: Live) -> None:
    assert live.post("/api/runs", {"preset": "unobtainium"}).status_code == 422
    assert live.post("/api/runs", {"faults": {"probability": {"gremlins": 1}}}).status_code == 422
    assert live.post("/api/runs", {"settings_overrides": {"nope": 1}}).status_code == 422


# ---- history and re-analysis ----------------------------------------------------------
def test_history_filter_and_offline_reanalysis(live: Live) -> None:
    rid = live.start()
    live.wait(rid)
    assert [r["id"] for r in live.get("/api/runs", simulated=True).json()] == [rid]
    assert live.get("/api/runs", simulated=False).json() == []
    bundle = live.get(f"/api/runs/{rid}/file").json()
    r = live.post("/api/reanalysis", bundle)
    assert r.status_code == 201
    body = r.json()
    stored, now = body["stored"], body["now"]
    assert (now["window"]["start"], now["window"]["end"]) == (stored["window"]["start"], stored["window"]["end"])
    assert now["conductivity"] == pytest.approx(stored["conductivity"], rel=1e-9)  # same code path
    assert live.get(f"/api/reanalysis/{body['id']}").json()["result"]["now"]["conductivity"] == now["conductivity"]
    bad = dict(bundle, iterations=[bundle["iterations"][0], {"times": [1.0], "rise": [1.0]}])
    assert live.post("/api/reanalysis", bad).status_code == 422


def test_web_page_is_served(live: Live) -> None:
    r = live.get("/")
    assert r.status_code == 200 and "Stop" in r.text and "WebSocket" in r.text


# ---- process shutdown ----------------------------------------------------------------
def test_process_shutdown_turns_heating_off(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as client:
        rid = client.post("/api/runs", json={**FAST_RUN, "preset": "pmma", "time_compression": 40}).json()["run_id"]
        while not any(e["type"] == "samples" for e in client.get(f"/api/runs/{rid}/events").json()):
            time.sleep(0.02)
        handle = app.state.manager.active
        assert handle.driver.heater_on
    assert not handle.driver.heater_on  # lifespan shutdown stopped the run
