import pytest

from tests.conftest import h


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "nope"}, {"X-API-Key": ""}])
def test_missing_or_bad_key_is_401(client, headers):
    assert client.get("/clients/C-001", headers=headers).status_code == 401
    assert client.post("/clients", json={"client_ref": "C-9"}, headers=headers).status_code == 401


@pytest.mark.parametrize("key", ["a-reader", "a-support"])
def test_non_writers_cannot_register(client, key):
    assert client.post("/clients", json={"client_ref": "C-9"}, headers=h(key)).status_code == 403


def test_registration_is_idempotent(client):
    assert client.post("/clients", json={"client_ref": "C-1"}, headers=h("a-writer")).status_code == 201
    r = client.post("/clients", json={"client_ref": "C-1"}, headers=h("a-writer-2"))
    assert r.status_code == 200 and r.json() == {"client_ref": "C-1"}


def test_forged_tenant_or_actor_in_body_is_rejected(client):
    for extra in [{"tenant_id": "tenant-b"}, {"actor_id": "mallory"}]:
        r = client.post("/clients", json={"client_ref": "C-1", **extra}, headers=h("a-writer"))
        assert r.status_code == 422
    assert client.get("/clients/C-1", headers=h("b-writer")).status_code == 404


def test_same_ref_in_two_tenants_is_isolated(seeded):
    assert seeded.get("/clients/C-001", headers=h("a-writer")).status_code == 200
    assert seeded.get("/clients/C-001", headers=h("b-writer")).status_code == 200
    assert seeded.get("/clients/B-ONLY", headers=h("a-writer")).status_code == 404
    assert seeded.get("/clients/C-002", headers=h("b-writer")).status_code == 404


def test_support_and_reader_lookup_returns_only_reference(seeded):
    for key in ["a-support", "a-reader"]:
        r = seeded.get("/clients/C-001", headers=h(key))
        assert r.status_code == 200 and r.json() == {"client_ref": "C-001"}
    assert seeded.get("/clients/B-ONLY", headers=h("a-support")).status_code == 404


@pytest.mark.parametrize("ref", ["", "a b", "x" * 129, 123])
def test_invalid_client_ref_rejected(client, ref):
    assert client.post("/clients", json={"client_ref": ref}, headers=h("a-writer")).status_code == 422
