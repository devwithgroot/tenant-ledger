"""Failure paths: lock timeout, mid-batch crash, restart. Retrying the same request must be safe."""
import pytest
from fastapi.testclient import TestClient

from app import db, ledger
from app.main import create_app
from tests.conftest import PRINCIPALS, bulk, db_rows, h, tx


def test_lock_timeout_returns_503_and_retry_is_safe(db_path):
    app = create_app(db_path, PRINCIPALS, busy_timeout_ms=100)
    client = TestClient(app)
    assert client.post("/clients", json={"client_ref": "C-001"}, headers=h("a-writer")).status_code == 201

    blocker = db.connect(db_path)
    blocker.execute("BEGIN IMMEDIATE")  # another writer holds the lock past the busy timeout
    try:
        r = bulk(client, [tx("T-1")])
        assert r.status_code == 503 and r.headers["Retry-After"] == "1"
        assert "locked" not in r.text and "SELECT" not in r.text  # no SQL details leaked
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    assert bulk(client, [tx("T-1")]).json()["results"][0]["status"] == "created"
    assert db_rows(db_path, "SELECT COUNT(*) FROM ledger_events") == [(1,)]


def test_mid_batch_failure_keeps_committed_rows_and_retry_recovers(app, seeded, db_path, monkeypatch):
    real_insert = ledger.insert_event
    calls = {"n": 0}

    def failing_insert(conn, principal, event):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated crash at the write boundary")
        return real_insert(conn, principal, event)

    monkeypatch.setattr(ledger, "insert_event", failing_insert)
    crashing = TestClient(app, raise_server_exceptions=False)
    rows = [tx("T-1", amount="1.00"), tx("T-2", amount="2.00"), tx("T-3", amount="3.00")]
    assert bulk(crashing, rows).status_code == 500
    # Row 1 committed before the crash; row 2 rolled back; row 3 never ran.
    assert db_rows(db_path, "SELECT external_id FROM ledger_events") == [("T-1",)]

    monkeypatch.setattr(ledger, "insert_event", real_insert)
    retry = bulk(seeded, rows).json()
    assert [r["status"] for r in retry["results"]] == ["duplicate", "created", "created"]
    assert db_rows(db_path, "SELECT SUM(amount_minor), COUNT(*) FROM ledger_events") == [(600, 3)]


def test_data_and_idempotency_survive_restart(db_path):
    first = TestClient(create_app(db_path, PRINCIPALS))
    first.post("/clients", json={"client_ref": "C-001"}, headers=h("a-writer"))
    created = bulk(first, [tx("T-1", amount="12.34")]).json()["results"][0]

    restarted = TestClient(create_app(db_path, PRINCIPALS))  # same file, fresh app and connections
    replay = bulk(restarted, [tx("T-1", amount="12.34")], key="a-writer-2").json()["results"][0]
    assert (replay["status"], replay["id"]) == ("duplicate", created["id"])
    r = restarted.get("/clients/C-001/balance", headers=h("a-reader")).json()
    assert r["balances"] == [{"currency": "USD", "balance_minor": 1234}]
    assert db_rows(db_path, "SELECT actor_id FROM ledger_events") == [("alice",)]
