import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.auth import Principal, key_digest
from app.main import create_app

# Test-only keys -> trusted principals. Two tenants, two writers in A, reader, support.
KEYS = {
    "a-writer": Principal("tenant-a", "alice", "writer"),
    "a-writer-2": Principal("tenant-a", "amir", "writer"),
    "a-reader": Principal("tenant-a", "ann-reader", "reader"),
    "a-support": Principal("tenant-a", "sam-support", "support"),
    "b-writer": Principal("tenant-b", "bob", "writer"),
}
PRINCIPALS = {key_digest(k): p for k, p in KEYS.items()}


PAST = "2026-01-10"  # fixed past date; future dates are derived from UTC today in tests


def h(key):
    return {"X-API-Key": key}


def tx(external_id, client_ref="C-001", kind="deposit", amount="10.00", currency="USD",
       effective_date=PAST, **extra):
    return {"external_id": external_id, "client_ref": client_ref, "kind": kind, "amount": amount,
            "currency": currency, "effective_date": effective_date, **extra}


def bulk(client, rows, key="a-writer"):
    return client.post("/transactions/bulk", json={"transactions": rows}, headers=h(key))


def db_rows(db_path, sql, params=()):
    """Direct DB check used to prove financial consequences, not just HTTP responses."""
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "ledger.db")


@pytest.fixture
def app(db_path):
    return create_app(db_path, PRINCIPALS)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def seeded(client):
    """C-001 exists in both tenants; C-002 only in A; B-ONLY only in B."""
    for key, ref in [("a-writer", "C-001"), ("a-writer", "C-002"), ("b-writer", "C-001"), ("b-writer", "B-ONLY")]:
        assert client.post("/clients", json={"client_ref": ref}, headers=h(key)).status_code == 201
    return client
