"""Command line: serve, run (start + follow), demo (one command, several presets), benchmark."""

from __future__ import annotations

import argparse
import asyncio
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from .client import RunFollower


def _print_event(ev: dict[str, Any]) -> None:
    if ev["type"] in ("samples", "equilibration"):
        return
    print(f"  [{ev['seq']:>4}] {ev['phase']:<9} {100 * ev['progress']:5.1f}%  {ev['message']}")


def follow(url: str, run_id: str, quiet: bool = False) -> dict[str, Any]:
    f = RunFollower(url, run_id, on_event=None if quiet else _print_event)
    return asyncio.run(f.follow())


def start(url: str, body: dict[str, Any]) -> str:
    r = httpx.post(f"{url}/api/runs", json=body, timeout=10)
    r.raise_for_status()
    return str(r.json()["run_id"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def serve_in_thread(port: int, data: str) -> Any:
    import uvicorn

    from .service.app import create_app

    server = uvicorn.Server(uvicorn.Config(create_app(data), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    return server


def cmd_demo(args: argparse.Namespace) -> None:
    port = args.port or _free_port()
    server = serve_in_thread(port, args.data)
    url = f"http://127.0.0.1:{port}"
    print(f"Service running at {url}  (open it in a browser to watch)")
    rows = []
    try:
        for preset in args.presets.split(","):
            print(f"\n== {preset} ==")
            rid = start(url, {"preset": preset, "time_compression": args.compression})
            run = follow(url, rid, quiet=args.quiet)
            res = run.get("result") or {}
            rows.append((preset, run["status"], res))
        print("\nsample   status     true λ     measured λ   error    CV")
        for preset, status, res in rows:
            if status == "completed":
                true = res["driver"]["true_conductivity"]
                print(f"{preset:<8} {status:<10} {true:<10.4g} {res['conductivity']:<12.4g} "
                      f"{100 * res['relative_error']:+6.2f}%  {res['repeatability']['cv_percent']:.3f}%")
            else:
                print(f"{preset:<8} {status}")
        if args.keep:
            print(f"\nService still running at {url}; Ctrl-C to quit.")
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m thermolab")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="run the API + web page")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--data", default="data")

    rp = sub.add_parser("run", help="start a run on a running service and follow it")
    rp.add_argument("--url", default="http://127.0.0.1:8000")
    rp.add_argument("--preset", default="pmma")
    rp.add_argument("--iterations", type=int)
    rp.add_argument("--noise", type=float)
    rp.add_argument("--seed", type=int, default=0)

    fp = sub.add_parser("follow", help="follow an existing run")
    fp.add_argument("run_id")
    fp.add_argument("--url", default="http://127.0.0.1:8000")

    dp = sub.add_parser("demo", help="start the service and measure several presets end to end")
    dp.add_argument("--presets", default="pmma,glass,brass")
    dp.add_argument("--compression", type=float, default=2000.0)
    dp.add_argument("--port", type=int, default=0)
    dp.add_argument("--data", default="data")
    dp.add_argument("--quiet", action="store_true")
    dp.add_argument("--keep", action="store_true", help="keep serving after the runs")

    bp = sub.add_parser("benchmark", help="score the pipeline against the simulator")
    bp.add_argument("--out", default="docs")

    args = p.parse_args(argv)
    if args.cmd == "serve":
        import uvicorn

        from .service.app import create_app

        uvicorn.run(create_app(args.data), host=args.host, port=args.port)
    elif args.cmd == "run":
        body: dict[str, Any] = {"preset": args.preset, "seed": args.seed}
        if args.iterations:
            body["precision_iterations"] = args.iterations
        if args.noise is not None:
            body["noise_k"] = args.noise
        rid = start(args.url, body)
        print(f"run {rid}")
        run = follow(args.url, rid)
        print(f"status: {run['status']}")
        if run.get("result"):
            r = run["result"]
            print(f"lambda = {r['conductivity']:.5g} W/(m K), CV {r['repeatability']['cv_percent']:.3f}%")
        if run.get("error"):
            print(f"error: {run['error']['code']}: {run['error']['message']} -> {run['error']['action']}")
    elif args.cmd == "follow":
        follow(args.url, args.run_id)
    elif args.cmd == "demo":
        cmd_demo(args)
    elif args.cmd == "benchmark":
        from .benchmark import main as bench

        bench(Path(args.out))
