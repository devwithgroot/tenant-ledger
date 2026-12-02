from tests.conftest import bulk, h, tx


def test_large_amounts_are_flagged_but_still_recorded(seeded):
    r = bulk(seeded, [
        tx("BIG", amount="100000.00"),                       # exactly at USD threshold
        tx("SMALL", amount="99999.99"),
        tx("YEN", amount="15000000", currency="JPY"),
        tx("BAD", amount="-100000.00"),                      # rejected rows carry no flags
    ]).json()
    flags = {x["external_id"]: x.get("flags") for x in r["results"]}
    assert flags == {"BIG": ["large_amount"], "SMALL": [], "YEN": ["large_amount"], "BAD": None}
    assert r["created"] == 3
    retry = bulk(seeded, [tx("BIG", amount="100000")]).json()["results"][0]
    assert retry["status"] == "duplicate" and retry["flags"] == ["large_amount"]


def test_history_items_carry_flags_on_both_transfer_legs(seeded):
    bulk(seeded, [tx("T", kind="transfer", destination_client_ref="C-002", amount="250000.00")])
    for ref in ["C-001", "C-002"]:
        items = seeded.get(f"/clients/{ref}/transactions", headers=h("a-reader")).json()["items"]
        assert items[0]["flags"] == ["large_amount"]


def test_review_queue_is_tenant_scoped(seeded):
    bulk(seeded, [tx("A-BIG", amount="500000.00"), tx("A-SMALL", amount="1.00")])
    bulk(seeded, [tx("B-BIG", amount="900000.00")], key="b-writer")
    body = seeded.get("/flags/large-amounts", headers=h("a-reader")).json()
    assert [i["external_id"] for i in body["items"]] == ["A-BIG"]
    assert {"currency": "USD", "threshold_minor": 10_000_000} in body["thresholds"]
    b_items = seeded.get("/flags/large-amounts", headers=h("b-writer")).json()["items"]
    assert [i["external_id"] for i in b_items] == ["B-BIG"]
    assert seeded.get("/flags/large-amounts", headers=h("a-support")).status_code == 403
