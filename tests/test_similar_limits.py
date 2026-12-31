"""Throttling of the ANN routes: the similar-labels rate limit, its result cache,
and the per-replica cap on concurrent ANN statements."""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from api.main import app  # noqa: E402
from api.routers import search  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    search._similar_limiter = None
    search._ann_gate = None
    search.reset_describe_cache()
    yield
    search._similar_limiter = None
    search._ann_gate = None
    search.reset_describe_cache()


@pytest.fixture
def client():
    return TestClient(app)


def stub_db(monkeypatch, hold: asyncio.Event | None = None) -> dict[str, int]:
    """Replace the database; counts lookups and ANN transactions opened."""
    counts = {"fetch_one": 0, "transactions": 0}

    async def fake_fetch_one(query, params=None, **_kwargs):
        counts["fetch_one"] += 1
        return {"vec": "[0.1,0.2]", "permit_num": "P-1"}

    class FakeCursor:
        async def execute(self, *_args, **_kwargs):
            if hold is not None:
                await hold.wait()

        async def fetchall(self):
            return []

    @asynccontextmanager
    async def fake_transaction_cursor():
        counts["transactions"] += 1
        yield FakeCursor()

    monkeypatch.setattr(search, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(search, "transaction_cursor", fake_transaction_cursor)
    return counts


def test_a_detail_page_view_gets_both_similar_sections(client, monkeypatch):
    counts = stub_db(monkeypatch)
    for scope in ("member", "others"):
        response = client.get("/api/colas/C1/similar", params={"limit": 8, "scope": scope})
        assert response.status_code == 200
        assert response.json() == []
    assert counts["transactions"] == 2


def test_a_burst_is_refused_before_touching_the_database(client, monkeypatch):
    counts = stub_db(monkeypatch)
    monkeypatch.setattr(search, "_similar_limiter", search.SlidingWindowLimiter(3, 60))

    responses = [client.get(f"/api/colas/C{i}/similar") for i in range(6)]

    assert [r.status_code for r in responses] == [200, 200, 200, 429, 429, 429]
    assert int(responses[-1].headers["Retry-After"]) >= 1
    # Only the three admitted requests reached the database.
    assert counts["transactions"] == 3
    assert counts["fetch_one"] == 3


def test_repeat_requests_are_served_from_cache_without_rescanning(client, monkeypatch):
    counts = stub_db(monkeypatch)
    for _ in range(3):
        assert client.get("/api/colas/C1/similar", params={"scope": "all"}).status_code == 200
    assert counts["transactions"] == 1
    # A different scope or limit is a different result set.
    client.get("/api/colas/C1/similar", params={"scope": "member"})
    client.get("/api/colas/C1/similar", params={"scope": "all", "limit": 5})
    assert counts["transactions"] == 3


def test_a_cache_hit_still_counts_against_the_limit(client, monkeypatch):
    stub_db(monkeypatch)
    monkeypatch.setattr(search, "_similar_limiter", search.SlidingWindowLimiter(2, 60))
    codes = [client.get("/api/colas/C1/similar").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_concurrent_ann_statements_are_capped(monkeypatch):
    async def scenario():
        hold = asyncio.Event()
        counts = stub_db(monkeypatch, hold)
        search._ann_gate = asyncio.Semaphore(1)
        monkeypatch.setattr(search, "_ANN_QUEUE_SECONDS", 0.05)

        first = asyncio.create_task(search._nearest_by_vector("[0.1]", 8, None, "C1"))
        await asyncio.sleep(0)
        with pytest.raises(HTTPException) as refused:
            await search._nearest_by_vector("[0.1]", 8, None, "C2")
        assert refused.value.status_code == 429
        assert "Retry-After" in refused.value.headers
        # The refused request never opened a transaction.
        assert counts["transactions"] == 1

        hold.set()
        assert await first == []
        # The slot is released once the statement finishes.
        assert await search._nearest_by_vector("[0.1]", 8, None, "C3") == []
        assert counts["transactions"] == 2

    asyncio.run(scenario())


def test_a_queued_ann_request_runs_once_a_slot_frees(monkeypatch):
    async def scenario():
        hold = asyncio.Event()
        counts = stub_db(monkeypatch, hold)
        search._ann_gate = asyncio.Semaphore(1)

        first = asyncio.create_task(search._nearest_by_vector("[0.1]", 8, None, "C1"))
        await asyncio.sleep(0)
        second = asyncio.create_task(search._nearest_by_vector("[0.1]", 8, None, "C2"))
        await asyncio.sleep(0.01)
        assert counts["transactions"] == 1

        hold.set()
        assert await first == [] and await second == []
        assert counts["transactions"] == 2

    asyncio.run(scenario())
