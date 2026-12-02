import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from app.export import format_minor
from tests.conftest import bulk, h, tx
from tests.test_reversal import reverse

TOMORROW = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()


def export(client, ref, key="a-reader", **params):
    return client.get(f"/clients/{ref}/export", params=params, headers=h(key))


def parse(response):
    return list(csv.DictReader(io.StringIO(response.text)))


def test_export_has_signed_exact_amounts_oldest_first(seeded):
    bulk(seeded, [
        tx("T-001", amount="100.25", effective_date="2026-01-10"),
        tx("T-003", kind="transfer", destination_client_ref="C-002", amount="20.00", effective_date="2026-01-11"),
        tx("JPY-1", amount="1500", currency="JPY", effective_date="2026-01-12"),
    ])
    r = export(seeded, "C-001")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"] == 'attachment; filename="C-001-transactions.csv"'
    rows = parse(r)
    assert [(x["external_id"], x["delta_minor"], x["delta"], x["currency"]) for x in rows] == [
        ("T-001", "10025", "100.25", "USD"), ("T-003", "-2000", "-20.00", "USD"), ("JPY-1", "1500", "1500", "JPY")]
    assert rows[0]["actor_id"] == "alice" and rows[1]["destination_client_ref"] == "C-002"
    incoming = parse(export(seeded, "C-002"))
    assert [(x["external_id"], x["delta"]) for x in incoming] == [("T-003", "20.00")]


def test_formula_injection_is_neutralised(seeded):
    event_id = bulk(seeded, [tx("-T1")]).json()["results"][0]["id"]
    # IDs may only start with '-' among formula characters; free-text reasons can start with anything.
    assert reverse(seeded, event_id, external_id="-REV", reason='=HYPERLINK("http://evil","x")').status_code == 201
    rows = parse(export(seeded, "C-001"))
    assert [x["external_id"] for x in rows] == ["'-T1", "'-REV"]
    assert rows[1]["reversal_reason"].startswith("'=HYPERLINK")
    assert rows[1]["delta"] == "-10.00"  # numeric columns are not altered


def test_date_range_filter(seeded):
    bulk(seeded, [tx(f"T-{d}", effective_date=f"2026-01-0{d}") for d in range(1, 6)])
    rows = parse(export(seeded, "C-001", from_date="2026-01-02", to_date="2026-01-04"))
    assert [x["external_id"] for x in rows] == ["T-2", "T-3", "T-4"]


@pytest.mark.parametrize("params", [
    {"from_date": "2026-01-05", "to_date": "2026-01-01"},
    {"to_date": TOMORROW},
    {"from_date": "2026-02-30"},
])
def test_bad_ranges_are_422(seeded, params):
    assert export(seeded, "C-001", **params).status_code == 422


def test_export_is_tenant_scoped_and_role_checked(seeded):
    bulk(seeded, [tx("A-1")])
    bulk(seeded, [tx("B-1")], key="b-writer")
    assert [x["external_id"] for x in parse(export(seeded, "C-001"))] == ["A-1"]
    assert [x["external_id"] for x in parse(export(seeded, "C-001", key="b-writer"))] == ["B-1"]
    assert export(seeded, "B-ONLY").status_code == 404
    assert export(seeded, "C-001", key="a-support").status_code == 403


def test_empty_export_has_header_only(seeded):
    rows = export(seeded, "C-002").text.splitlines()
    assert len(rows) == 1 and rows[0].startswith("effective_date,recorded_at,id")


def test_export_size_cap(app, seeded):
    app.state.export_max_rows = 2
    bulk(seeded, [tx("T-1"), tx("T-2")])
    assert export(seeded, "C-001").status_code == 200
    bulk(seeded, [tx("T-3")])
    r = export(seeded, "C-001")
    assert r.status_code == 422 and "narrow the date range" in r.json()["detail"]


@pytest.mark.parametrize("minor, currency, text", [
    (10025, "USD", "100.25"), (5, "USD", "0.05"), (-2000, "EUR", "-20.00"), (1500, "JPY", "1500"), (-7, "JPY", "-7"),
])
def test_format_minor_is_exact(minor, currency, text):
    assert format_minor(minor, currency) == text
