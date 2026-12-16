"""SQLite for runs and events, plus one folder per run.

Run folder layout (``<data>/runs/<run_id>/``):
  request.json      the start request as received
  events.jsonl      one JSON event per line, same content as the events table
  transients.jsonl  every acquired transient (raw resistances, rise, usable flag)
  result.json       final result (or error)
  run.json          the run file for offline re-analysis (format "thermolab-run/1")

SQLite calls are short and made from the event loop under a lock; this keeps
the demo simple. A production service would move them off the loop.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

TERMINAL = ("completed", "failed", "cancelled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, created REAL, updated REAL, status TEXT, phase TEXT,
    progress REAL, message TEXT, simulated INTEGER, request TEXT, result TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL, seq INTEGER NOT NULL, ts REAL, type TEXT, phase TEXT,
    progress REAL, message TEXT, data TEXT, UNIQUE(run_id, seq)
);
CREATE TABLE IF NOT EXISTS reanalyses (
    id TEXT PRIMARY KEY, created REAL, source_run_id TEXT, result TEXT
);
"""


class Storage:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        (self.data_dir / "runs").mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.data_dir / "lab.sqlite3", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._seq: dict[str, int] = {}

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def run_dir(self, run_id: str) -> Path:
        return self.data_dir / "runs" / run_id

    # --- runs ---
    def create_run(self, run_id: str, request: dict[str, Any], simulated: bool) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, now, now, "running", "setup", 0.0, "starting", int(simulated),
                 json.dumps(request), None, None),
            )
            self._db.commit()
            self._seq[run_id] = 0
        d = self.run_dir(run_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / "request.json").write_text(json.dumps(request, indent=2))

    def update_snapshot(self, run_id: str, **fields: Any) -> None:
        cols = []
        vals: list[Any] = []
        for k, v in fields.items():
            cols.append(f"{k}=?")
            vals.append(json.dumps(v) if k in ("result", "error", "request") and v is not None else v)
        cols.append("updated=?")
        vals.append(time.time())
        with self._lock:
            self._db.execute(f"UPDATE runs SET {', '.join(cols)} WHERE id=?", (*vals, run_id))
            self._db.commit()

    @staticmethod
    def _run_row(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        for k in ("request", "result", "error"):
            out[k] = json.loads(out[k]) if out[k] else None
        out["simulated"] = bool(out["simulated"])
        return out

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            last = self._db.execute("SELECT MAX(seq) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
        if row is None:
            return None
        out = self._run_row(row)
        out["last_seq"] = last or 0
        return out

    def list_runs(self, simulated: bool | None = None, limit: int = 100) -> list[dict[str, Any]]:
        q = "SELECT id, created, updated, status, phase, progress, message, simulated FROM runs"
        args: tuple[Any, ...] = ()
        if simulated is not None:
            q += " WHERE simulated=?"
            args = (int(simulated),)
        q += " ORDER BY created DESC LIMIT ?"
        with self._lock:
            rows = self._db.execute(q, (*args, limit)).fetchall()
        return [{**dict(r), "simulated": bool(r["simulated"])} for r in rows]

    # --- events ---
    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        """Assign the next sequence number and persist (DB + run folder)."""
        with self._lock:
            if run_id not in self._seq:
                last = self._db.execute("SELECT MAX(seq) FROM events WHERE run_id=?", (run_id,)).fetchone()[0]
                self._seq[run_id] = last or 0
            seq = self._seq[run_id] + 1
            ev = {"run_id": run_id, "seq": seq, "ts": time.time(), **event}
            self._db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                (run_id, seq, ev["ts"], ev["type"], ev["phase"], ev["progress"], ev["message"],
                 json.dumps(ev.get("data"))),
            )
            self._db.commit()
            self._seq[run_id] = seq
        with open(self.run_dir(run_id) / "events.jsonl", "a") as fh:
            fh.write(json.dumps(ev) + "\n")
        return ev

    def events_after(self, run_id: str, after: int = 0, limit: int = 100000) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?", (run_id, after, limit)
            ).fetchall()
        return [{**dict(r), "data": json.loads(r["data"]) if r["data"] else None} for r in rows]

    # --- files ---
    def append_transient(self, run_id: str, record: dict[str, Any]) -> None:
        with open(self.run_dir(run_id) / "transients.jsonl", "a") as fh:
            fh.write(json.dumps(record) + "\n")

    def write_json(self, run_id: str, name: str, payload: dict[str, Any]) -> Path:
        path = self.run_dir(run_id) / name
        path.write_text(json.dumps(payload, indent=2))
        return path

    def read_json(self, run_id: str, name: str) -> dict[str, Any] | None:
        path = self.run_dir(run_id) / name
        return json.loads(path.read_text()) if path.exists() else None

    # --- re-analysis ---
    def save_reanalysis(self, rid: str, source_run_id: str | None, result: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("INSERT INTO reanalyses VALUES (?,?,?,?)",
                             (rid, time.time(), source_run_id, json.dumps(result)))
            self._db.commit()

    def get_reanalysis(self, rid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM reanalyses WHERE id=?", (rid,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "result": json.loads(row["result"])}
