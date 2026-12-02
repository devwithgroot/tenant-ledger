import json

import pytest

from app.auth import key_digest
from app.config import ConfigError, create_app_from_env
from app.ratelimit import TenantRateLimiter
from tests.conftest import h


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def limited(app, client):
    clock = FakeClock()
    app.state.rate_limiter = TenantRateLimiter(limit=3, window_seconds=60, clock=clock)
    return client, clock


def test_firm_over_limit_gets_429_and_other_firm_is_unaffected(limited):
    client, clock = limited
    for _ in range(3):
        assert client.get("/clients/X", headers=h("a-reader")).status_code == 404
    r = client.post("/clients", json={"client_ref": "C-9"}, headers=h("a-writer"))  # same firm, other key
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert client.get("/clients/X", headers=h("b-writer")).status_code == 404  # tenant B has its own budget
    clock.now += 30
    assert client.get("/clients/X", headers=h("a-reader")).headers["Retry-After"] == "30"


def test_limit_resets_after_window_and_blocked_write_did_not_happen(limited):
    client, clock = limited
    for _ in range(3):
        client.get("/clients/X", headers=h("a-writer"))
    assert client.post("/clients", json={"client_ref": "C-9"}, headers=h("a-writer")).status_code == 429
    clock.now += 60
    assert client.get("/clients/C-9", headers=h("a-writer")).status_code == 404  # 429 wrote nothing
    assert client.post("/clients", json={"client_ref": "C-9"}, headers=h("a-writer")).status_code == 201


def test_unauthenticated_requests_do_not_use_a_firm_budget(limited):
    client, _ = limited
    for _ in range(10):
        assert client.get("/clients/X", headers=h("bad-key")).status_code == 401
    assert client.get("/clients/X", headers=h("a-reader")).status_code == 404
    assert client.get("/health").status_code == 200  # public route is not limited


@pytest.mark.parametrize("rate", ["0", "-1", "abc", "1.5", ""])
def test_invalid_rate_limit_env_fails(db_path, rate):
    principals = {key_digest("k"): {"tenant_id": "t", "actor_id": "a", "role": "writer"}}
    environ = {"LEDGER_DB_PATH": db_path, "LEDGER_PRINCIPALS": json.dumps(principals),
               "LEDGER_RATE_LIMIT_PER_MINUTE": rate}
    with pytest.raises(ConfigError):
        create_app_from_env(environ)
