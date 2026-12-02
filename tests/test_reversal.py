from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import bulk, db_rows, h, tx
from tests.test_concurrency import run_together
from tests.test_ledger import balance

TOMORROW = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def reverse(client, event_id, external_id="REV-1", effective_date="2026-01-12", reason="Wrong amount",
            key="a-writer", **extra):
    body = {"external_id": external_id, "effective_date": effective_date, "reason": reason, **extra}
    return client.post(f"/transactions/{event_id}/reverse", json=body, headers=h(key))


def create(client, row, key="a-writer"):
    result = bulk(client, [row], key=key).json()["results"][0]
    assert result["status"] == "created"
    return result["id"]


def event_count(db_path):
    return db_rows(db_path, "SELECT COUNT(*) FROM ledger_events")[0][0]


def test_reversal_appends_inverse_and_keeps_original(seeded, db_path):
    original_id = create(seeded, tx("T-1", amount="100.00", effective_date="2026-01-10"))
    original_before = db_rows(db_path, "SELECT * FROM ledger_events WHERE id = ?", (original_id,))
    r = reverse(seeded, original_id, key="a-writer-2", reason="  Custodian corrected  ")
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "created" and body["reversal_of"] == original_id

    assert db_rows(db_path, "SELECT * FROM ledger_events WHERE id = ?", (original_id,)) == original_before
    assert balance(seeded, "C-001", "2026-01-11") == {"USD": 10000}  # before reversal date: unchanged
    assert balance(seeded, "C-001", "2026-01-12") == {"USD": 0}
    assert db_rows(db_path, "SELECT actor_id, reversal_reason, kind, amount_minor FROM ledger_events WHERE id = ?",
                   (body["id"],)) == [("amir", "Custodian corrected", "deposit", 10000)]
    items = seeded.get("/clients/C-001/transactions", headers=h("a-reader")).json()["items"]
    assert [(i["external_id"], i["delta_minor"], i["reversal_of"]) for i in items] == [
        ("REV-1", -10000, original_id), ("T-1", 10000, None)]


def test_reversing_a_transfer_restores_both_sides(seeded):
    bulk(seeded, [tx("T-001", amount="100.25")])
    transfer_id = create(seeded, tx("T-003", kind="transfer", destination_client_ref="C-002",
                                    amount="20.00", effective_date="2026-01-11"))
    assert reverse(seeded, transfer_id, effective_date="2026-01-12").status_code == 201
    assert balance(seeded, "C-001", "2026-01-12") == {"USD": 10025}
    assert balance(seeded, "C-002", "2026-01-12") == {"USD": 0}
    assert balance(seeded, "C-001", "2026-01-11") == {"USD": 8025}
    assert balance(seeded, "C-002", "2026-01-11") == {"USD": 2000}


def test_identical_retry_returns_same_reversal(seeded, db_path):
    original_id = create(seeded, tx("T-1"))
    first = reverse(seeded, original_id).json()
    retry = reverse(seeded, original_id, key="a-writer-2")
    assert retry.status_code == 200 and retry.json()["id"] == first["id"]
    assert event_count(db_path) == 2


@pytest.mark.parametrize("second", [
    {"external_id": "REV-2"},                 # second reversal, new id
    {"reason": "Different reason"},           # same id, changed request
    {"effective_date": "2026-01-13"},
])
def test_second_or_changed_reversal_conflicts(seeded, db_path, second):
    original_id = create(seeded, tx("T-1"))
    assert reverse(seeded, original_id).status_code == 201
    assert reverse(seeded, original_id, **second).status_code == 409
    assert event_count(db_path) == 2


def test_cannot_reverse_a_reversal(seeded, db_path):
    original_id = create(seeded, tx("T-1"))
    reversal_id = reverse(seeded, original_id).json()["id"]
    assert reverse(seeded, reversal_id, external_id="REV-2").status_code == 409
    assert event_count(db_path) == 2


def test_reversal_external_id_shares_namespace_with_events(seeded, db_path):
    original_id = create(seeded, tx("T-1"))
    assert reverse(seeded, original_id, external_id="T-1").status_code == 409
    assert event_count(db_path) == 1


def test_other_tenant_or_unknown_event_is_404(seeded, db_path):
    b_event = create(seeded, tx("T-1"), key="b-writer")
    assert reverse(seeded, b_event).status_code == 404
    assert reverse(seeded, "no-such-id").status_code == 404
    assert event_count(db_path) == 1


@pytest.mark.parametrize("override", [
    {"effective_date": "2026-01-09"},         # before the original
    {"effective_date": TOMORROW},
    {"effective_date": "2026-02-30"},
    {"reason": "   "},
    {"reason": "x" * 501},
    {"amount": "5.00"},                       # caller cannot choose the amount
    {"actor_id": "mallory"},
])
def test_invalid_reversal_requests_are_422(seeded, db_path, override):
    original_id = create(seeded, tx("T-1", effective_date="2026-01-10"))
    assert reverse(seeded, original_id, **override).status_code == 422
    assert event_count(db_path) == 1


@pytest.mark.parametrize("key", ["a-reader", "a-support"])
def test_non_writers_cannot_reverse(seeded, db_path, key):
    original_id = create(seeded, tx("T-1"))
    assert reverse(seeded, original_id, key=key).status_code == 403
    assert event_count(db_path) == 1


def test_simultaneous_reversals_with_different_ids(app, seeded, db_path):
    original_id = create(seeded, tx("T-1"))
    outcomes = run_together(app, lambda c, i: reverse(c, original_id, external_id=f"REV-{i}").status_code)
    assert sorted(code for _, code in outcomes).count(201) == 1
    assert all(code in (201, 409) for _, code in outcomes)
    assert db_rows(db_path, "SELECT COUNT(*) FROM ledger_events WHERE reversal_of = ?", (original_id,)) == [(1,)]
