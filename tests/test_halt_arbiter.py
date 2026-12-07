from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app import DB_PATH, app, init_db

client = TestClient(app)


def test_health_and_cpp17_cusum_core() -> None:
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["human_in_the_loop"] is True
    assert body["cpp17_core"]["available"] is True
    assert "7/7_ASSERTIONS_PASSED" in body["cpp17_core"]["banner"]


def test_bearing_drift_triggers_pending_operator_halt_never_silent_auto() -> None:
    res = client.post("/api/replay", json={"scenario": "bearing_drift"})
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "PENDING_OPERATOR_HALT"
    assert body["auto_actuated"] is False
    assert body["onset_tick"] >= 18


def test_load_loss_negative_cusum_and_dual_fault_not_masked() -> None:
    r_loss = client.post("/api/replay", json={"scenario": "load_loss"})
    assert r_loss.status_code == 200
    assert r_loss.json()["state"] == "PENDING_OPERATOR_HALT"
    assert r_loss.json()["peak_cusum_neg"] >= 4.5

    r_dual = client.post("/api/replay", json={"scenario": "dual_fault"})
    assert r_dual.status_code == 200
    d = r_dual.json()
    assert d["state"] == "CRITICAL_DUAL_FAULT_HOLD"
    assert d["sensor_dropouts"] == 4
    assert d["onset_tick"] >= 20
    assert d["auto_actuated"] is False


def test_sensor_dropout_honestly_holds_instead_of_guessing() -> None:
    res = client.post("/api/replay", json={"scenario": "sensor_dropout"})
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "SENSOR_FAULT_HOLD"
    assert body["sensor_dropouts"] == 5


def test_custom_telemetry_analyze_endpoint() -> None:
    samples = [
        {"tick": 0, "vibration_mm_s": 2.2, "temp_c": 55.0, "sensor_ok": True},
        {"tick": 1, "vibration_mm_s": 2.3, "temp_c": 91.5, "sensor_ok": True},
    ]
    res = client.post("/api/analyze", json={"samples": samples})
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "PENDING_OPERATOR_HALT"
    assert body["onset_tick"] == 1
    assert body["auto_actuated"] is False


def test_operator_confirmation_requires_two_step_and_hash_chain_verifies() -> None:
    import sqlite3
    from backend.app import DB_PATH

    # Reset DB to clean state for deterministic hash-chain & tamper test
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM operator_decisions")

    # Omitting two_step_confirmed must default to False -> 422
    omitted = client.post(
        "/api/confirm",
        json={
            "scenario": "bearing_drift",
            "operator_id": "OP-SHIFT-A",
            "decision": "CONFIRM_CONTROLLED_HALT",
            "reason": "Omitted second step",
        },
    )
    assert omitted.status_code == 422

    res = client.post(
        "/api/confirm",
        json={
            "scenario": "bearing_drift",
            "operator_id": "OP-SHIFT-A",
            "decision": "CONFIRM_CONTROLLED_HALT",
            "reason": "Bearing CUSUM crossed 4.5 threshold",
            "two_step_confirmed": True,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["recorded"] is True
    assert len(body["entry_hash"]) == 64

    v = client.get("/api/audit/verify")
    assert v.status_code == 200
    assert v.json()["chain_valid"] is True
    assert v.json()["verified_entries"] == 1

    # Tamper with reason in SQLite directly -> verify MUST detect break
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE operator_decisions SET reason = 'TAMPERED_REASON'")
    v_bad = client.get("/api/audit/verify")
    assert v_bad.status_code == 200
    assert v_bad.json()["chain_valid"] is False

    # Restore clean valid entry
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM operator_decisions")
    assert client.post(
        "/api/confirm",
        json={
            "scenario": "bearing_drift",
            "operator_id": "OP-SHIFT-A",
            "decision": "CONFIRM_CONTROLLED_HALT",
            "reason": "Clean post-test record",
            "two_step_confirmed": True,
        },
    ).status_code == 200
    assert client.get("/api/audit/verify").json()["chain_valid"] is True


def test_legacy_unhashed_db_migration_backfills_and_verifies() -> None:
    import sqlite3
    from backend.app import DB_PATH, init_db

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM operator_decisions")
        conn.execute(
            "INSERT INTO operator_decisions (created_at, created_at_ms, scenario, operator_id, decision, reason, prev_hash, entry_hash) VALUES (?, 0, ?, ?, ?, ?, '', '')",
            (1700000000.123, "bearing_drift", "OP-LEGACY", "CONFIRM_CONTROLLED_HALT", "Pre-upgrade decision"),
        )
    init_db()
    v = client.get("/api/audit/verify")
    assert v.status_code == 200
    assert v.json()["chain_valid"] is True
    assert v.json()["verified_entries"] == 1

    # Tampering by inserting a blank-hash row into an already-hashed chain must NOT be silently rehashed
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO operator_decisions (created_at, created_at_ms, scenario, operator_id, decision, reason, prev_hash, entry_hash) VALUES (?, 0, ?, ?, ?, ?, '', '')",
            (1700000001.0, "bearing_drift", "OP-TAMPER", "CONFIRM_CONTROLLED_HALT", "Injected unhashed row"),
        )
    init_db()
    assert client.get("/api/audit/verify").json()["chain_valid"] is False

    # Leave DB clean
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM operator_decisions")


def test_descending_ticks_rejected_and_huge_values_bounded() -> None:
    bad_ticks = client.post(
        "/api/analyze",
        json={"samples": [{"tick": 5, "vibration_mm_s": 2.2, "temp_c": 55.0}, {"tick": 5, "vibration_mm_s": 2.2, "temp_c": 55.0}]},
    )
    assert bad_ticks.status_code == 422

    huge_val = client.post(
        "/api/analyze",
        json={"samples": [{"tick": 0, "vibration_mm_s": 1e308, "temp_c": 55.0}]},
    )
    assert huge_val.status_code == 200
    assert huge_val.json()["sensor_dropouts"] == 1
