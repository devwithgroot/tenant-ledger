from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import bulk, h, tx

TOMORROW = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def balance(client, ref, as_of=None, key="a-writer"):
    params = {"as_of": as_of} if as_of else {}
    r = client.get(f"/clients/{ref}/balance", params=params, headers=h(key))
    assert r.status_code == 200, r.text
    return {b["currency"]: b["balance_minor"] for b in r.json()["balances"]}


def test_brief_example_transfer_moves_money_on_both_sides(seeded):
    r = bulk(seeded, [
        tx("T-001", amount="100.25", effective_date="2026-01-10"),
        tx("T-002", kind="fee", amount="-1.00"),
        tx("T-003", kind="transfer", destination_client_ref="C-002", amount="20.00", effective_date="2026-01-11"),
    ]).json()
    assert (r["created"], r["rejected"]) == (2, 1)
    assert balance(seeded, "C-001", "2026-01-11") == {"USD": 8025}
    assert balance(seeded, "C-002", "2026-01-11") == {"USD": 2000}
    assert balance(seeded, "C-001", "2026-01-10") == {"USD": 10025}
    assert balance(seeded, "C-002", "2026-01-10") == {}  # no events yet: no implied currency
    r = seeded.get("/clients/C-001/balance", params={"as_of": "2026-01-11"}, headers=h("a-writer"))
    assert r.json() == {"client_ref": "C-001", "as_of": "2026-01-11",
                        "balances": [{"currency": "USD", "balance_minor": 8025}]}


def test_inclusive_historical_cutoff(seeded):
    bulk(seeded, [
        tx("D", amount="100.00", effective_date="2026-01-05"),
        tx("W", kind="withdrawal", amount="30.00", effective_date="2026-01-10"),
        tx("F", kind="fee", amount="2.50", effective_date="2026-01-15"),
    ])
    assert balance(seeded, "C-001", "2026-01-04") == {}
    assert balance(seeded, "C-001", "2026-01-05") == {"USD": 10000}
    assert balance(seeded, "C-001", "2026-01-10") == {"USD": 7000}
    assert balance(seeded, "C-001", "2026-01-14") == {"USD": 7000}
    assert balance(seeded, "C-001", "2026-01-15") == {"USD": 6750}
    assert balance(seeded, "C-001") == {"USD": 6750}  # default: today


def test_currencies_never_mixed_and_sorted(seeded):
    bulk(seeded, [tx("U", amount="1.00"), tx("J", amount="500", currency="JPY"), tx("E", amount="2.00", currency="EUR")])
    r = seeded.get("/clients/C-001/balance", headers=h("a-reader")).json()
    assert r["balances"] == [{"currency": "EUR", "balance_minor": 200},
                             {"currency": "JPY", "balance_minor": 500},
                             {"currency": "USD", "balance_minor": 100}]


def test_negative_balance_allowed(seeded):
    bulk(seeded, [tx("W", kind="withdrawal", amount="5.00")])
    assert balance(seeded, "C-001") == {"USD": -500}


@pytest.mark.parametrize("as_of", ["2026-02-30", "2026-1-01", "bad", TOMORROW])
def test_invalid_or_future_as_of_is_422(seeded, as_of):
    r = seeded.get("/clients/C-001/balance", params={"as_of": as_of}, headers=h("a-writer"))
    assert r.status_code == 422


def test_tenants_see_only_their_own_balance_and_history(seeded):
    bulk(seeded, [tx("T-1", amount="1.00")])
    bulk(seeded, [tx("T-1", amount="7.00")], key="b-writer")
    assert balance(seeded, "C-001") == {"USD": 100}
    assert balance(seeded, "C-001", key="b-writer") == {"USD": 700}
    items = seeded.get("/clients/C-001/transactions", headers=h("b-writer")).json()["items"]
    assert [(i["external_id"], i["delta_minor"]) for i in items] == [("T-1", 700)]
    for path in ["/clients/B-ONLY/balance", "/clients/B-ONLY/transactions"]:
        assert seeded.get(path, headers=h("a-writer")).status_code == 404


def test_history_shows_both_transfer_legs_newest_first(seeded):
    bulk(seeded, [
        tx("D", amount="50.00", effective_date="2026-01-01"),
        tx("T", kind="transfer", destination_client_ref="C-002", amount="20.00", effective_date="2026-01-02"),
    ])
    src = seeded.get("/clients/C-001/transactions", headers=h("a-reader")).json()["items"]
    assert [(i["external_id"], i["delta_minor"]) for i in src] == [("T", -2000), ("D", 5000)]
    dst = seeded.get("/clients/C-002/transactions", headers=h("a-reader")).json()["items"]
    assert [(i["external_id"], i["delta_minor"], i["client_ref"]) for i in dst] == [("T", 2000, "C-001")]
    assert dst[0]["actor_id"] == "alice" and dst[0]["recorded_at"].endswith("Z")
    # conservation: the transfer itself creates or destroys no money
    assert balance(seeded, "C-001")["USD"] + balance(seeded, "C-002")["USD"] == 5000


def test_history_pagination(seeded):
    bulk(seeded, [tx(f"T-{i}", effective_date=f"2026-01-0{i}") for i in range(1, 6)])
    page = seeded.get("/clients/C-001/transactions", params={"limit": 2, "offset": 1}, headers=h("a-writer")).json()
    assert [i["external_id"] for i in page["items"]] == ["T-4", "T-3"]
    for params in [{"limit": 0}, {"limit": 201}, {"offset": -1}]:
        assert seeded.get("/clients/C-001/transactions", params=params, headers=h("a-writer")).status_code == 422


@pytest.mark.parametrize("path", ["/clients/C-001/balance", "/clients/C-001/transactions"])
def test_support_cannot_see_money(seeded, path):
    assert seeded.get(path, headers=h("a-support")).status_code == 403
    assert seeded.get("/clients/NOPE/balance", headers=h("a-writer")).status_code == 404
