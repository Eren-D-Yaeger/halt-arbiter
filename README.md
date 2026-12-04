# HaltArbiter

**Human-in-the-Loop Industrial E-Stop & Streaming CUSUM Anomaly Arbiter** built for **MACHINE AGE (\$10,000)**.

## Why HaltArbiter?
Autonomous black-box industrial AI that silently trips factory spindles causes costly false shutdowns and erodes operator trust. **HaltArbiter** pairs a **C++17** streaming CUSUM + EWMA detector with mandatory **human-in-the-loop two-step interlock confirmation** and an immutable SQLite WAL operator audit trail.

## Architecture
- **C++17 Core (`core/cusum_watch.cpp`)**: Streaming two-sided CUSUM + EWMA telemetry detector (`4/4` deterministic assertions, 0 false alarms on nominal baseline, explicit `SENSOR_FAULT_HOLD` on telemetry dropouts).
- **Python FastAPI + SQLite WAL (`backend/app.py`)**: Replay endpoints (`/api/replay`) and signed operator confirmation (`/api/confirm`) with `auto_actuated: false` hard invariant.
- **TypeScript Safety Yellow-Black Clipboard UI (`web/` & `docs/`)**: Dual-channel SVG oscilloscope, fault-injection buttons, operator interlock console, and zero-backend GitHub Pages parity.

## Quick Verification
```bash
g++ -O3 -std=c++17 core/cusum_watch.cpp -o core/cusum_watch.exe
./core/cusum_watch.exe --bench
python -m pytest -v
```

## Safety & Data Notice
Uses synthetic CNC spindle telemetry for demonstration; not SIL/ISO-13849 certified safety hardware.
