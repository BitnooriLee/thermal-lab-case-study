"""FastAPI service: REST for runs, WebSocket for live events, static UI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from ..presets import PRESETS
from ..settings import DEFAULT_SETTINGS
from .bundle import reanalyse
from .events import TERMINAL_EVENTS, EventBus
from .models import StartRequest
from .runs import InstrumentBusy, RunManager
from .storage import TERMINAL, Storage

STATIC = Path(__file__).resolve().parent.parent / "static"
WS_UNKNOWN_RUN = 4404  # application close code: no such run


def create_app(data_dir: Path | str | None = None, keepalive_s: float | None = None) -> FastAPI:
    data = Path(data_dir or os.environ.get("THERMOLAB_DATA", "data"))
    ping_every = keepalive_s if keepalive_s is not None else DEFAULT_SETTINGS.keepalive_s

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        storage = Storage(data)
        bus = EventBus(storage)
        app.state.storage = storage
        app.state.bus = bus
        app.state.manager = RunManager(storage, bus)
        yield
        await app.state.manager.shutdown()  # heating off on process shutdown
        storage.close()

    app = FastAPI(title="thermolab demo", lifespan=lifespan)

    def storage_of(request: Request | WebSocket) -> Storage:
        return request.app.state.storage  # type: ignore[no-any-return]

    def manager_of(request: Request) -> RunManager:
        return request.app.state.manager  # type: ignore[no-any-return]

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        m = manager_of(request)
        # Never touch the driver here: while a run is active it owns the instrument.
        return {
            "service": "ok",
            "driver": "busy" if m.busy else "idle",
            "active_run": m.active.run_id if m.active else None,
        }

    @app.get("/api/presets")
    async def presets() -> list[dict[str, Any]]:
        return [{"key": p.key, "name": p.name, "conductivity": p.conductivity,
                 "diffusivity": p.diffusivity} for p in PRESETS.values()]

    @app.post("/api/runs", status_code=201)
    async def start_run(req: StartRequest, request: Request) -> dict[str, str]:
        try:
            run_id = await manager_of(request).start(req)
        except InstrumentBusy as exc:
            raise HTTPException(409, f"instrument busy with run {exc}") from exc
        return {"run_id": run_id}

    @app.post("/api/runs/{run_id}/stop", status_code=202)
    async def stop_run(run_id: str, request: Request) -> dict[str, Any]:
        if storage_of(request).get_run(run_id) is None:
            raise HTTPException(404, "unknown run")
        return {"stopping": await manager_of(request).stop(run_id)}

    @app.get("/api/runs")
    async def list_runs(request: Request, simulated: bool | None = None) -> list[dict[str, Any]]:
        return storage_of(request).list_runs(simulated)

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, request: Request) -> dict[str, Any]:
        run = storage_of(request).get_run(run_id)
        if run is None:
            raise HTTPException(404, "unknown run")
        return run

    @app.get("/api/runs/{run_id}/events")
    async def get_events(run_id: str, request: Request, after: int = 0) -> list[dict[str, Any]]:
        st = storage_of(request)
        if st.get_run(run_id) is None:
            raise HTTPException(404, "unknown run")
        return st.events_after(run_id, after)

    @app.get("/api/runs/{run_id}/file")
    async def run_file(run_id: str, request: Request) -> JSONResponse:
        bundle = storage_of(request).read_json(run_id, "run.json")
        if bundle is None:
            raise HTTPException(404, "no run file (run unknown or not completed)")
        return JSONResponse(bundle, headers={"Content-Disposition": f'attachment; filename="{run_id}.json"'})

    @app.post("/api/reanalysis", status_code=201)
    async def upload_reanalysis(request: Request) -> dict[str, Any]:
        try:
            bundle = json.loads(await request.body())
            result = await asyncio.to_thread(reanalyse, bundle, DEFAULT_SETTINGS)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(422, f"invalid run file: {exc}") from exc
        rid = uuid.uuid4().hex[:12]
        storage_of(request).save_reanalysis(rid, result.get("source_run_id"), result)
        return {"id": rid, **result}

    @app.get("/api/reanalysis/{rid}")
    async def get_reanalysis(rid: str, request: Request) -> dict[str, Any]:
        r = storage_of(request).get_reanalysis(rid)
        if r is None:
            raise HTTPException(404, "unknown re-analysis")
        return r

    @app.websocket("/ws/runs/{run_id}")
    async def ws_run(websocket: WebSocket, run_id: str, after: int = 0) -> None:
        st: Storage = websocket.app.state.storage
        bus: EventBus = websocket.app.state.bus
        await websocket.accept()
        if st.get_run(run_id) is None:
            await websocket.close(code=WS_UNKNOWN_RUN, reason="unknown run")
            return
        queue = bus.subscribe(run_id)  # subscribe first, then replay: no gap
        send_lock = asyncio.Lock()

        async def send(msg: dict[str, Any]) -> None:
            async with send_lock:
                await websocket.send_json(msg)

        async def pinger() -> None:
            while True:
                await asyncio.sleep(ping_every)
                await send({"kind": "ping"})

        async def receiver() -> None:
            while True:
                await websocket.receive_text()

        ping_task = asyncio.create_task(pinger())
        recv_task = asyncio.create_task(receiver())
        last = after
        try:
            for ev in st.events_after(run_id, after):
                await send({"kind": "event", **ev})
                last = ev["seq"]
            run = st.get_run(run_id)
            if run is not None and run["status"] in TERMINAL and last >= run["last_seq"]:
                await send({"kind": "state", "run": run})
                await websocket.close(code=1000)
                return
            while True:
                get_task = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({get_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
                if recv_task in done:
                    get_task.cancel()
                    return  # client went away
                ev = get_task.result()
                if ev["seq"] <= last:
                    continue
                await send({"kind": "event", **ev})
                last = ev["seq"]
                if ev["type"] in TERMINAL_EVENTS:
                    await send({"kind": "state", "run": st.get_run(run_id)})
                    await websocket.close(code=1000)
                    return
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            ping_task.cancel()
            recv_task.cancel()
            bus.unsubscribe(run_id, queue)

    return app
