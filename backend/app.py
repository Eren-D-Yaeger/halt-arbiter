from __future__ import annotations

import json
import math
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
CORE_EXE = ROOT / "core" / "cusum_watch.exe"
WEB_DIR = ROOT / "web"
DB_PATH = ROOT / "data" / "interlock_log.sqlite3"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="HaltArbiter Human-in-the-Loop Safety Interlock", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS operator_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                scenario TEXT NOT NULL,
                operator_id TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL
            )
            """
        )


init_db()


class ReplayRequest(BaseModel):
    scenario: str = Field(default="bearing_drift", pattern="^(nominal|bearing_drift|thermal_spike|sensor_dropout)$")
    cusum_threshold: float = Field(default=4.5, ge=1.5, le=12.0)


class ConfirmRequest(BaseModel):
    scenario: str
    operator_id: str = "OP-SHIFT-A"
    decision: str = Field(pattern="^(CONFIRM_CONTROLLED_HALT|OVERRIDE_CONTINUE_MONITOR)$")
    reason: str = "Verified spindle vibration trend on work order"


def generate_and_analyze(scenario: str, h_thresh: float) -> dict[str, Any]:
    mu0 = 2.2
    k_slack = 0.35
    s_pos = 0.0
    ewma = mu0
    onset = -1
    dropouts = 0
    series = []

    for t in range(40):
        vib = 2.15 + 0.12 * math.sin(t * 0.5)
        tmp = 54.0 + 0.8 * math.cos(t * 0.3)
        ok = True
        if scenario == "bearing_drift" and t >= 18:
            vib += (t - 17) * 0.19
            tmp += (t - 17) * 0.9
        elif scenario == "thermal_spike" and t >= 22:
            tmp += (t - 21) * 3.8
            vib += 0.3
        elif scenario == "sensor_dropout" and 15 <= t <= 19:
            ok = False

        if not ok:
            dropouts += 1
        else:
            ewma = 0.25 * vib + 0.75 * ewma
            s_pos = max(0.0, s_pos + (vib - mu0 - k_slack))
            if onset == -1 and (s_pos >= h_thresh or tmp >= 88.0):
                onset = t

        series.append(
            {
                "tick": t,
                "vibration": round(vib, 2) if ok else None,
                "temp_c": round(tmp, 1) if ok else None,
                "cusum": round(s_pos, 2),
                "ewma": round(ewma, 2),
                "sensor_ok": ok,
            }
        )

    state = "RUN_NOMINAL"
    if dropouts >= 3:
        state = "SENSOR_FAULT_HOLD"
    elif onset != -1:
        state = "PENDING_OPERATOR_HALT"

    return {
        "scenario": scenario,
        "state": state,
        "onset_tick": onset,
        "peak_cusum": round(max(p["cusum"] for p in series), 2),
        "peak_temp_c": round(max((p["temp_c"] or 0.0) for p in series), 1),
        "sensor_dropouts": dropouts,
        "auto_actuated": False,  # Hard invariant: never silently auto-halts without human sign-off
        "threshold": h_thresh,
        "series": series,
        "disclaimer": "Synthetic CNC telemetry prototype for MACHINE AGE — NOT SIL/ISO-13849 certified safety hardware.",
    }


def probe_cpp() -> dict[str, Any]:
    if not CORE_EXE.exists():
        return {"available": False}
    try:
        proc = subprocess.run([str(CORE_EXE), "--bench"], capture_output=True, text=True, timeout=5, check=True)
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        return {"available": True, "banner": lines[0], "metrics": json.loads(lines[-1])}
    except Exception as exc:
        return {"available": False, "error": str(exc)}


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "HaltArbiter", "human_in_the_loop": True, "cpp17_core": probe_cpp()}


@app.post("/api/replay")
def replay(req: ReplayRequest) -> dict[str, Any]:
    return generate_and_analyze(req.scenario, req.cusum_threshold)


@app.post("/api/confirm")
def confirm(req: ConfirmRequest) -> dict[str, Any]:
    ts = time.time()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO operator_decisions (created_at, scenario, operator_id, decision, reason) VALUES (?, ?, ?, ?, ?)",
            (ts, req.scenario, req.operator_id, req.decision, req.reason),
        )
        rows = conn.execute(
            "SELECT id, created_at, scenario, operator_id, decision, reason FROM operator_decisions ORDER BY id DESC LIMIT 8"
        ).fetchall()
    return {
        "recorded": True,
        "history": [
            {
                "id": r[0],
                "created_at": r[1],
                "scenario": r[2],
                "operator_id": r[3],
                "decision": r[4],
                "reason": r[5],
            }
            for r in rows
        ],
    }


if (WEB_DIR / "dist").exists():
    app.mount("/dist", StaticFiles(directory=str(WEB_DIR / "dist")), name="dist")


@app.get("/styles.css")
def styles_css() -> FileResponse:
    return FileResponse(WEB_DIR / "styles.css")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
