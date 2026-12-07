# HaltArbiter — Human-in-the-Loop Industrial E-Stop & Two-Sided CUSUM Arbiter

Built for **MACHINE AGE (\$10,000)**.

## Why HaltArbiter?
Autonomous black-box industrial AI that silently trips factory spindles causes costly false shutdowns and erodes operator trust. **HaltArbiter** pairs a **C++17** streaming two-sided CUSUM + EWMA detector with mandatory **human-in-the-loop two-step interlock confirmation** (`auto_actuated: false` hard invariant) and a **SHA-256 hash-chained SQLite WAL** operator audit log.

## Architecture (v2)
- **C++17 Core (`core/cusum_watch.cpp`)**: Compiles cleanly with `-Wall -Wextra -Werror`. Streaming two-sided CUSUM (`s_pos` for bearing vibration drift, `s_neg` for sudden belt/load loss) + EWMA + thermal runaway guard (`>= 88°C`) + non-finite (`NaN/Inf`) sample rejection. Enforces `CRITICAL_DUAL_FAULT_HOLD` so sensor dropouts never mask a confirmed anomaly onset (`6/6` deterministic assertions, 0 false alarms on nominal baseline).
- **Python FastAPI + Tamper-Evident SQLite WAL (`backend/app.py`)**:
  - `POST /api/replay` (6 deterministic scenarios including `load_loss` and `dual_fault`)
  - `POST /api/analyze` (arbitrary custom telemetry stream evaluation)
  - `POST /api/confirm` (strict two-step interlock confirmation + SHA-256 hash-chained WAL persistence)
  - `GET /api/audit/verify` (full cryptographic chain integrity verification)
- **TypeScript Safety Yellow-Black Clipboard UI (`web/` & `docs/`)**: Dual-channel SVG oscilloscope, fault-injection buttons, operator interlock console, and zero-backend GitHub Pages preview (`https://eren-d-yaeger.github.io/halt-arbiter/`).

## Quick Verification
```bash
g++ -O3 -std=c++17 -Wall -Wextra -Werror core/cusum_watch.cpp -o core/cusum_watch.exe
./core/cusum_watch.exe --bench
python -m pytest tests -v
```

## Safety, Limitations & Honest Disclosure
- Uses synthetic CNC spindle telemetry for demonstration; **NOT** SIL / ISO-13849 / IEC-61508 certified safety hardware.
- Hash-chained SQLite WAL detects post-hoc row tampering locally; production plant deployments should anchor head hashes to an external WORM store.
- Built with AI-assisted engineering; all C++17 benchmarks, FastAPI routes, and hash-chain verification tests were executed and verified locally.
