"""Real concurrent requests against one file DB. Each thread uses its own TestClient,
and each request opens its own SQLite connection. We never assert which thread wins."""
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from tests.conftest import bulk, db_rows, tx

THREADS = 8


def run_together(app, make_call):
    barrier = threading.Barrier(THREADS, timeout=10)

    def worker(i):
        client = TestClient(app)
        barrier.wait()  # release all requests at the same moment
        return i, make_call(client, i)

    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        futures = [pool.submit(worker, i) for i in range(THREADS)]
        return [f.result(timeout=30) for f in futures]


def test_simultaneous_identical_requests_create_exactly_one(app, seeded, db_path):
    outcomes = run_together(app, lambda c, i: bulk(c, [tx("T-1", amount="5.00")]).json()["results"][0])
    statuses = sorted(o["status"] for _, o in outcomes)
    assert statuses == ["created"] + ["duplicate"] * (THREADS - 1)
    assert len({o["id"] for _, o in outcomes}) == 1  # everyone got the same event id
    assert db_rows(db_path, "SELECT COUNT(*), SUM(amount_minor) FROM ledger_events") == [(1, 500)]


def test_simultaneous_same_id_different_amounts(app, seeded, db_path):
    amount_for = lambda i: "1.00" if i % 2 else "2.00"
    outcomes = run_together(app, lambda c, i: bulk(c, [tx("T-1", amount=amount_for(i))]).json()["results"][0])
    winners = [i for i, o in outcomes if o["status"] == "created"]
    assert len(winners) == 1
    winning_amount = amount_for(winners[0])
    for i, o in outcomes:
        if i != winners[0]:
            expected = "duplicate" if amount_for(i) == winning_amount else "conflict"
            assert o["status"] == expected
    stored = db_rows(db_path, "SELECT amount_minor FROM ledger_events")
    assert stored == [(100 if winning_amount == "1.00" else 200,)]
