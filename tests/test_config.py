import json

import pytest
from fastapi.testclient import TestClient

from app.auth import key_digest
from app.config import ConfigError, create_app_from_env

DIGEST = key_digest("a-long-random-production-key")


def env(db_path, principals):
    return {"LEDGER_DB_PATH": db_path, "LEDGER_PRINCIPALS": json.dumps(principals)}


def test_env_config_serves_with_configured_key(db_path):
    app = create_app_from_env(env(db_path, {DIGEST: {"tenant_id": "t1", "actor_id": "ops", "role": "writer"}}))
    client = TestClient(app)
    headers = {"X-API-Key": "a-long-random-production-key"}
    assert client.post("/clients", json={"client_ref": "C-1"}, headers=headers).status_code == 201
    assert client.get("/clients/C-1", headers={"X-API-Key": DIGEST}).status_code == 401  # digest is not a key


@pytest.mark.parametrize("principals", [
    {},                                                                            # no principals
    {"not-a-digest": {"tenant_id": "t", "actor_id": "a", "role": "writer"}},
    {DIGEST.upper(): {"tenant_id": "t", "actor_id": "a", "role": "writer"}},
    {DIGEST: {"tenant_id": "t", "actor_id": "a", "role": "admin"}},                 # unknown role
    {DIGEST: {"tenant_id": "t", "actor_id": "a"}},                                  # missing role
    {DIGEST: {"tenant_id": "t", "actor_id": "a", "role": "writer", "x": "y"}},      # extra field
    {DIGEST: {"tenant_id": " ", "actor_id": "a", "role": "writer"}},                # blank tenant
    {DIGEST: {"tenant_id": 1, "actor_id": "a", "role": "writer"}},
    [],
])
def test_invalid_principals_fail_at_startup(db_path, principals):
    with pytest.raises(ConfigError):
        create_app_from_env(env(db_path, principals))


@pytest.mark.parametrize("environ", [
    {},
    {"LEDGER_DB_PATH": "x.db"},
    {"LEDGER_PRINCIPALS": "{}"},
    {"LEDGER_DB_PATH": "x.db", "LEDGER_PRINCIPALS": "{not json"},
])
def test_missing_or_malformed_env_fails(environ):
    with pytest.raises(ConfigError):
        create_app_from_env(environ)
