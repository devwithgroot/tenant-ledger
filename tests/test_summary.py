from datetime import datetime, timezone

import pytest

from tests.conftest import bulk, h, tx
from tests.test_ledger import balance
from tests.test_reversal import reverse


def summary(client, ref, month, key="a-reader"):
    r = client.get(f"/clients/{ref}/summary", params={"month": month}, headers=h(key))
    assert r.status_code == 200, r.text
    return {s["currency"]: (s["inflow_minor"], s["outflow_minor"], s["fee_minor"], s["net_change_minor"])
            for s in r.json()["summary"]}


@pytest.fixture
def january(seeded):
    ids = {r["external_id"]: r["id"] for r in bulk(seeded, [
        tx("DEC", amount="1000.00", effective_date="2025-12-31"),       # previous month: excluded
        tx("D1", amount="100.00", effective_date="2026-01-01"),         # first day: included
        tx("W1", kind="withdrawal", amount="30.00", effective_date="2026-01-05"),
        tx("F1", kind="fee", amount="2.50", effective_date="2026-01-10"),
        tx("TOUT", kind="transfer", destination_client_ref="C-002", amount="20.00", effective_date="2026-01-15"),
        tx("TIN", client_ref="C-002", kind="transfer", destination_client_ref="C-001", amount="5.00",
           effective_date="2026-01-20"),
        tx("EUR", amount="50.00", currency="EUR", effective_date="2026-01-31"),  # last day: included
        tx("FEB", amount="999.00", effective_date="2026-02-01"),        # next month: excluded
    ]).json()["results"]}
    assert reverse(seeded, ids["W1"], external_id="REV-W1", effective_date="2026-01-25").status_code == 201
    assert reverse(seeded, ids["F1"], external_id="REV-F1", effective_date="2026-02-03").status_code == 201
    bulk(seeded, [tx("B-JAN", amount="777.00")], key="b-writer")  # other tenant, same ref and month
    return seeded


def test_monthly_buckets_boundaries_and_reversals(january):
    # USD inflow: 100 deposit + 5 incoming transfer. Outflow: 30 withdrawal + 20 outgoing - 30 reversed.
    assert summary(january, "C-001", "2026-01") == {
        "EUR": (5000, 0, 0, 5000),
        "USD": (10500, 2000, 250, 8250),
    }
    # The fee reversal is dated in February, so it reduces February's fee bucket below zero.
    assert summary(january, "C-001", "2026-02") == {"USD": (99900, 0, -250, 100150)}
    assert summary(january, "C-002", "2026-01") == {"USD": (2000, 500, 0, 1500)}


def test_net_change_matches_balance_difference(january):
    before = balance(january, "C-001", "2025-12-31")["USD"]
    after = balance(january, "C-001", "2026-01-31")["USD"]
    assert summary(january, "C-001", "2026-01")["USD"][3] == after - before


def test_other_tenant_activity_not_included(january):
    assert summary(january, "C-001", "2026-01", key="b-writer") == {"USD": (77700, 0, 0, 77700)}


def test_empty_month_returns_empty_list(seeded):
    assert summary(seeded, "C-001", "2025-06") == {}


def _next_month():
    today = datetime.now(timezone.utc).date()
    return f"{today.year + 1}-01" if today.month == 12 else f"{today.year}-{today.month + 1:02d}"


@pytest.mark.parametrize("month", ["2026-13", "2026-00", "2026-1", "bad", "0000-01", "2026-01-01", _next_month()])
def test_invalid_or_future_month_is_422(seeded, month):
    r = seeded.get("/clients/C-001/summary", params={"month": month}, headers=h("a-reader"))
    assert r.status_code == 422


def test_summary_access_rules(seeded):
    assert seeded.get("/clients/C-001/summary", headers=h("a-reader")).status_code == 422  # month required
    assert seeded.get("/clients/C-001/summary", params={"month": "2026-01"},
                      headers=h("a-support")).status_code == 403
    assert seeded.get("/clients/B-ONLY/summary", params={"month": "2026-01"},
                      headers=h("a-reader")).status_code == 404
