from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
CORE_EXE = ROOT / "core" / "cusum_watch.exe"
WEB_DIR = ROOT / "web"
DB_PATH = ROOT / "data" / "interlock_log.sqlite3"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
DB_LOCK = threading.Lock()
GENESIS_HASH = "0" * 64

app = FastAPI(title="HaltArbiter Human-in-the-Loop Safety Interlock", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _compute_entry_hash(
    prev_hash: str,
    created_at_ms: int,
    scenario: str,
    operator_id: str,
    decision: str,
    reason: str,
) -> str:
    payload = json.dumps(
        [prev_hash, created_at_ms, scenario, operator_id, decision, reason],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def init_db() -> None:
    with DB_LOCK, sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS operator_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                created_at_ms INTEGER NOT NULL DEFAULT 0,
                scenario TEXT NOT NULL,
                operator_id TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL,
                prev_hash TEXT NOT NULL DEFAULT '',
                entry_hash TEXT NOT NULL DEFAULT ''
            )
            """
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info(operator_decisions)").fetchall()}
        if "created_at_ms" not in cols:
            conn.execute("ALTER TABLE operator_decisions ADD COLUMN created_at_ms INTEGER NOT NULL DEFAULT 0")
        if "prev_hash" not in cols:
            conn.execute("ALTER TABLE operator_decisions ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''")
        if "entry_hash" not in cols:
            conn.execute("ALTER TABLE operator_decisions ADD COLUMN entry_hash TEXT NOT NULL DEFAULT ''")
        # Backfill ONLY a pure legacy pre-upgrade table (all rows unhashed); never rehash existing chains
        legacy = conn.execute(
            "SELECT id, created_at, created_at_ms, scenario, operator_id, decision, reason, prev_hash, entry_hash FROM operator_decisions ORDER BY id ASC"
        ).fetchall()
        if legacy and all(not row[8] for row in legacy):
            prev_h = GENESIS_HASH
            for rid, c_at, c_ms, sc, op, dec, rsn, _cur_prev, _cur_hash in legacy:
                ms = c_ms if c_ms else int(round(float(c_at) * 1000))
                new_h = _compute_entry_hash(prev_h, ms, sc, op, dec, rsn)
                conn.execute(
                    "UPDATE operator_decisions SET created_at_ms=?, prev_hash=?, entry_hash=? WHERE id=?",
                    (ms, prev_h, new_h, rid),
                )
                prev_h = new_h


init_db()


class ReplayRequest(BaseModel):
    scenario: str = Field(
        default="bearing_drift",
        pattern="^(nominal|bearing_drift|thermal_spike|sensor_dropout|load_loss|dual_fault)$",
    )
    cusum_threshold: float = Field(default=4.5, ge=1.5, le=12.0)


class TelemetryPoint(BaseModel):
    tick: int = Field(ge=0, le=100000)
    vibration_mm_s: Optional[float] = None
    temp_c: Optional[float] = None
    sensor_ok: bool = True


class AnalyzeRequest(BaseModel):
    samples: List[TelemetryPoint] = Field(min_length=1, max_length=2000)
    mu0: float = Field(default=2.2, ge=0.1, le=50.0)
    k_slack: float = Field(default=0.35, ge=0.05, le=10.0)
    cusum_threshold: float = Field(default=4.5, ge=1.5, le=12.0)


class ConfirmRequest(BaseModel):
    scenario: str = Field(pattern="^(nominal|bearing_drift|thermal_spike|sensor_dropout|load_loss|dual_fault|custom)$")
    operator_id: str = Field(default="OP-SHIFT-A", min_length=2, max_length=64)
    decision: str = Field(pattern="^(CONFIRM_CONTROLLED_HALT|OVERRIDE_CONTINUE_MONITOR)$")
    reason: str = Field(default="Verified spindle vibration trend on work order", min_length=4, max_length=240)
    two_step_confirmed: bool = False


def analyze_samples(
    samples: List[dict[str, Any]],
    *,
    scenario: str,
    mu0: float = 2.2,
    k_slack: float = 0.35,
    h_thresh: float = 4.5,
) -> dict[str, Any]:
    s_pos = 0.0
    s_neg = 0.0
    ewma = mu0
    onset = -1
    dropouts = 0
    series = []

    MAX_CUSUM = 1e6
    prev_tick: Optional[int] = None
    for smp in samples:
        t = int(smp["tick"])
        if prev_tick is not None and t <= prev_tick:
            raise HTTPException(status_code=422, detail=f"Telemetry ticks must be strictly increasing (got {t} after {prev_tick})")
        prev_tick = t
        vib = smp.get("vibration_mm_s")
        tmp = smp.get("temp_c")
        ok = bool(smp.get("sensor_ok", True))
        if (
            not ok
            or vib is None
            or tmp is None
            or not math.isfinite(float(vib))
            or not math.isfinite(float(tmp))
            or float(vib) < 0.0
            or float(vib) > 500.0
            or float(tmp) < -50.0
            or float(tmp) > 500.0
        ):
            dropouts += 1
            series.append(
                {
                    "tick": t,
                    "vibration": None,
                    "temp_c": None,
                    "cusum": round(s_pos, 2),
                    "cusum_neg": round(s_neg, 2),
                    "ewma": round(ewma, 2),
                    "sensor_ok": False,
                }
            )
            continue

        fvib = float(vib)
        ftmp = float(tmp)
        ewma = 0.25 * fvib + 0.75 * ewma
        s_pos = min(MAX_CUSUM, max(0.0, s_pos + (fvib - mu0 - k_slack)))
        s_neg = min(MAX_CUSUM, max(0.0, s_neg + (mu0 - fvib - k_slack)))
        if onset == -1 and (s_pos >= h_thresh or s_neg >= h_thresh or ftmp >= 88.0):
            onset = t

        series.append(
            {
                "tick": t,
                "vibration": round(fvib, 2),
                "temp_c": round(ftmp, 1),
                "cusum": round(s_pos, 2),
                "cusum_neg": round(s_neg, 2),
                "ewma": round(ewma, 2),
                "sensor_ok": True,
            }
        )

    state = "RUN_NOMINAL"
    if dropouts >= 3 and onset != -1:
        state = "CRITICAL_DUAL_FAULT_HOLD"
    elif dropouts >= 3:
        state = "SENSOR_FAULT_HOLD"
    elif onset != -1:
        state = "PENDING_OPERATOR_HALT"

    return {
        "scenario": scenario,
        "state": state,
        "onset_tick": onset,
        "peak_cusum": round(max((p["cusum"] for p in series), default=0.0), 2),
        "peak_cusum_neg": round(max((p["cusum_neg"] for p in series), default=0.0), 2),
        "peak_temp_c": round(max(((p["temp_c"] if p["temp_c"] is not None else 0.0) for p in series), default=0.0), 1),
        "sensor_dropouts": dropouts,
        "auto_actuated": False,  # Hard invariant: never silently auto-halts without human sign-off
        "threshold": h_thresh,
        "series": series,
        "disclaimer": "Synthetic CNC telemetry prototype for MACHINE AGE — NOT SIL/ISO-13849 certified safety hardware.",
    }


def generate_and_analyze(scenario: str, h_thresh: float) -> dict[str, Any]:
    samples: List[dict[str, Any]] = []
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
        elif scenario == "load_loss" and t >= 16:
            vib = 0.25
        elif scenario == "dual_fault":
            if 10 <= t <= 13:
                ok = False
            if t >= 20:
                tmp += (t - 19) * 4.5
        samples.append({"tick": t, "vibration_mm_s": vib, "temp_c": tmp, "sensor_ok": ok})
    return analyze_samples(samples, scenario=scenario, h_thresh=h_thresh)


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
    return {"ok": True, "service": "HaltArbiter", "version": "2.0.0", "human_in_the_loop": True, "cpp17_core": probe_cpp()}


@app.post("/api/replay")
def replay(req: ReplayRequest) -> dict[str, Any]:
    return generate_and_analyze(req.scenario, req.cusum_threshold)


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest) -> dict[str, Any]:
    return analyze_samples(
        [s.model_dump() for s in req.samples],
        scenario="custom",
        mu0=req.mu0,
        k_slack=req.k_slack,
        h_thresh=req.cusum_threshold,
    )


@app.post("/api/confirm")
def confirm(req: ConfirmRequest) -> dict[str, Any]:
    if not req.two_step_confirmed:
        raise HTTPException(status_code=422, detail="Two-step operator interlock confirmation is required")
    ts_ms = int(time.time() * 1000)
    ts = ts_ms / 1000.0
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=5.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            last_row = conn.execute(
                "SELECT entry_hash FROM operator_decisions ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = last_row[0] if (last_row and last_row[0]) else GENESIS_HASH
            entry_hash = _compute_entry_hash(prev_hash, ts_ms, req.scenario, req.operator_id, req.decision, req.reason)
            conn.execute(
                "INSERT INTO operator_decisions (created_at, created_at_ms, scenario, operator_id, decision, reason, prev_hash, entry_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, ts_ms, req.scenario, req.operator_id, req.decision, req.reason, prev_hash, entry_hash),
            )
            conn.execute("COMMIT")
            rows = conn.execute(
                "SELECT id, created_at_ms, scenario, operator_id, decision, reason, entry_hash FROM operator_decisions ORDER BY id DESC LIMIT 8"
            ).fetchall()
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    return {
        "recorded": True,
        "entry_hash": entry_hash,
        "prev_hash": prev_hash,
        "history": [
            {
                "id": r[0],
                "created_at": r[1] / 1000.0,
                "created_at_ms": r[1],
                "scenario": r[2],
                "operator_id": r[3],
                "decision": r[4],
                "reason": r[5],
                "entry_hash": r[6],
            }
            for r in rows
        ],
    }


@app.get("/api/audit/verify")
def verify_audit_chain() -> dict[str, Any]:
    with DB_LOCK, sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT id, created_at_ms, scenario, operator_id, decision, reason, prev_hash, entry_hash FROM operator_decisions ORDER BY id ASC"
        ).fetchall()
    expected_prev = GENESIS_HASH
    for row in rows:
        rid, ts_ms, scenario, op_id, decision, reason, prev_h, entry_h = row
        if not entry_h or prev_h != expected_prev:
            return {"ok": False, "chain_valid": False, "broken_at_id": rid, "verified_entries": 0}
        recomputed = _compute_entry_hash(prev_h, ts_ms, scenario, op_id, decision, reason)
        if recomputed != entry_h:
            return {"ok": False, "chain_valid": False, "broken_at_id": rid, "verified_entries": 0}
        expected_prev = entry_h
    return {"ok": True, "chain_valid": True, "verified_entries": len(rows), "head_hash": expected_prev}


if (WEB_DIR / "dist").exists():
    app.mount("/dist", StaticFiles(directory=str(WEB_DIR / "dist")), name="dist")


@app.get("/styles.css")
def styles_css() -> FileResponse:
    return FileResponse(WEB_DIR / "styles.css")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
