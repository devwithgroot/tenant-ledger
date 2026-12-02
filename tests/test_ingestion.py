from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import bulk, db_rows, h, tx

TOMORROW = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def count_events(db_path, tenant="tenant-a"):
    return db_rows(db_path, "SELECT COUNT(*) FROM ledger_events WHERE tenant_id = ?", (tenant,))[0][0]


def test_mixed_batch_keeps_valid_rows_in_order(seeded, db_path):
    missing_amount = tx("T-2")
    del missing_amount["amount"]
    rows = [tx("T-1", amount="100.25"), missing_amount, 5, None, tx("T-5", amount="-1.00"),
            tx("T-6", kind="fee", amount="1.25")]
    r = bulk(seeded, rows)
    assert r.status_code == 200
    body = r.json()
    assert [x["status"] for x in body["results"]] == [
        "created", "rejected", "rejected", "rejected", "rejected", "created"]
    assert [x["index"] for x in body["results"]] == list(range(6))
    assert body["results"][1]["code"] == "invalid_amount" and body["results"][1]["external_id"] == "T-2"
    assert body["results"][2]["external_id"] is None  # scalar row: identified by index only
    assert body["results"][4]["message"] == "Amount must be positive"
    assert (body["total"], body["created"], body["rejected"], body["duplicates"], body["conflicts"]) == (6, 2, 4, 0, 0)
    assert db_rows(db_path, "SELECT external_id, amount_minor FROM ledger_events ORDER BY external_id") == [
        ("T-1", 10025), ("T-6", 125)]


@pytest.mark.parametrize("override, code", [
    ({"amount": "0"}, "invalid_amount"),
    ({"amount": "0.00"}, "invalid_amount"),
    ({"amount": 10.5}, "invalid_amount"),           # JSON float
    ({"amount": 10}, "invalid_amount"),             # JSON integer
    ({"amount": "NaN"}, "invalid_amount"),
    ({"amount": "Infinity"}, "invalid_amount"),
    ({"amount": "1e3"}, "invalid_amount"),
    ({"amount": "10.001"}, "invalid_amount"),
    ({"amount": " 10.00"}, "invalid_amount"),
    ({"amount": "+10"}, "invalid_amount"),
    ({"amount": "10000000000.01"}, "invalid_amount"),  # 10^12 + 1 minor units
    ({"amount": "1.5", "currency": "JPY"}, "invalid_amount"),
    ({"currency": "usd"}, "invalid_currency"),
    ({"currency": "XYZ"}, "invalid_currency"),
    ({"effective_date": "2026-02-30"}, "invalid_date"),
    ({"effective_date": "2026-1-05"}, "invalid_date"),
    ({"effective_date": TOMORROW}, "invalid_date"),
    ({"kind": "refund"}, "invalid_row"),
    ({"tenant_id": "tenant-b"}, "invalid_row"),     # forged tenant field
    ({"actor_id": "mallory"}, "invalid_row"),       # forged actor field
])
def test_invalid_rows_rejected_and_nothing_written(seeded, db_path, override, code):
    r = bulk(seeded, [tx("BAD-1", **override)])
    assert r.status_code == 200
    result = r.json()["results"][0]
    assert result["status"] == "rejected" and result["code"] == code
    assert count_events(db_path) == 0


def test_max_amount_and_jpy_accepted(seeded, db_path):
    r = bulk(seeded, [tx("BIG", amount="10000000000.00"), tx("JPY-1", amount="1500", currency="JPY")])
    assert r.json()["created"] == 2
    assert db_rows(db_path, "SELECT amount_minor, currency FROM ledger_events ORDER BY external_id") == [
        (1_000_000_000_000, "USD"), (1500, "JPY")]


def test_exact_arithmetic_and_currencies_stay_separate(seeded, db_path):
    bulk(seeded, [tx("A", amount="0.10"), tx("B", amount="0.20"), tx("C", amount="5.00", currency="INR")])
    sums = db_rows(db_path, "SELECT currency, SUM(amount_minor) FROM ledger_events GROUP BY currency ORDER BY currency")
    assert sums == [("INR", 500), ("USD", 30)]


def test_canonical_retry_is_duplicate_and_keeps_original_actor(seeded, db_path):
    first = bulk(seeded, [tx("T-1", amount="10")]).json()["results"][0]
    before = db_rows(db_path, "SELECT id, actor_id, recorded_at FROM ledger_events")
    retry = bulk(seeded, [tx("T-1", amount="10.00")], key="a-writer-2").json()
    assert retry["results"][0]["status"] == "duplicate"
    assert retry["results"][0]["id"] == first["id"]
    assert (retry["created"], retry["duplicates"]) == (0, 1)
    assert db_rows(db_path, "SELECT id, actor_id, recorded_at FROM ledger_events") == before
    assert before[0][1] == "alice"


@pytest.mark.parametrize("change", [
    {"amount": "10.01"}, {"client_ref": "C-002"}, {"kind": "withdrawal"},
    {"effective_date": "2026-01-09"}, {"currency": "EUR"},
    {"kind": "transfer", "destination_client_ref": "C-002"},
])
def test_same_external_id_with_different_fields_conflicts(seeded, db_path, change):
    bulk(seeded, [tx("T-1")])
    r = bulk(seeded, [tx("T-1", **change)]).json()
    assert r["results"][0]["status"] == "conflict" and r["conflicts"] == 1
    assert db_rows(db_path, "SELECT client_ref, kind, amount_minor, currency, effective_date FROM ledger_events") == [
        ("C-001", "deposit", 1000, "USD", "2026-01-10")]


def test_tenants_share_external_id_and_client_ref_independently(seeded, db_path):
    assert bulk(seeded, [tx("T-1", amount="1.00")]).json()["created"] == 1
    assert bulk(seeded, [tx("T-1", amount="2.00")], key="b-writer").json()["created"] == 1
    assert db_rows(db_path, "SELECT tenant_id, amount_minor FROM ledger_events ORDER BY tenant_id") == [
        ("tenant-a", 100), ("tenant-b", 200)]


@pytest.mark.parametrize("row, code", [
    (tx("X", client_ref="B-ONLY"), "client_not_found"),        # other tenant's client
    (tx("X", client_ref="NOPE"), "client_not_found"),
    (tx("X", kind="transfer", destination_client_ref="B-ONLY"), "client_not_found"),
    (tx("X", kind="transfer", destination_client_ref="C-001"), "invalid_transfer"),  # self
    (tx("X", kind="transfer"), "invalid_transfer"),             # no destination
    (tx("X", destination_client_ref="C-002"), "invalid_transfer"),  # deposit with destination
])
def test_bad_clients_and_transfers_write_nothing(seeded, db_path, row, code):
    result = bulk(seeded, [row]).json()["results"][0]
    assert (result["status"], result["code"]) == ("rejected", code)
    if code == "client_not_found":
        assert result["message"] == "Client not found"  # same message: no cross-tenant leak
    assert count_events(db_path) == 0


@pytest.mark.parametrize("body", [
    {"transactions": []},
    {"transactions": [tx(f"T-{i}") for i in range(201)]},
    {"transactions": "nope"},
    [tx("T-1")],
    {"transactions": [tx("T-1")], "tenant_id": "tenant-b"},
])
def test_bad_envelope_is_422(seeded, db_path, body):
    assert seeded.post("/transactions/bulk", json=body, headers=h("a-writer")).status_code == 422
    assert count_events(db_path) == 0


@pytest.mark.parametrize("key", ["a-reader", "a-support"])
def test_non_writers_cannot_ingest(seeded, db_path, key):
    assert bulk(seeded, [tx("T-1")], key=key).status_code == 403
    assert count_events(db_path) == 0
