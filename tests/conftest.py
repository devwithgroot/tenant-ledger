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


def h(key):
    return {"X-API-Key": key}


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
