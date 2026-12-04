from fastapi.testclient import TestClient

from backend.app import app

client = TestClient(app)


def test_health_and_cpp17_cusum_core():
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["human_in_the_loop"] is True
    assert body["cpp17_core"]["available"] is True
    assert "4/4_ASSERTIONS_PASSED" in body["cpp17_core"]["banner"]


def test_bearing_drift_triggers_pending_operator_halt_never_silent_auto():
    res = client.post("/api/replay", json={"scenario": "bearing_drift"})
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "PENDING_OPERATOR_HALT"
    assert body["auto_actuated"] is False
    assert body["onset_tick"] >= 18


def test_sensor_dropout_honestly_holds_instead_of_guessing():
    res = client.post("/api/replay", json={"scenario": "sensor_dropout"})
    assert res.status_code == 200
    body = res.json()
    assert body["state"] == "SENSOR_FAULT_HOLD"
    assert body["sensor_dropouts"] == 5


def test_operator_confirmation_persists_to_sqlite():
    res = client.post(
        "/api/confirm",
        json={
            "scenario": "bearing_drift",
            "operator_id": "OP-SHIFT-A",
            "decision": "CONFIRM_CONTROLLED_HALT",
            "reason": "Bearing CUSUM crossed 4.5 threshold",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["recorded"] is True
    assert len(body["history"]) >= 1
