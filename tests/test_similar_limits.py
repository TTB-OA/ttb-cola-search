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


def reset():
    search._limiter = None
    search._similar_limiter = None
    search._ann_gate = None
    search._image_vector_cache.clear()
    search.reset_describe_cache()


@pytest.fixture(autouse=True)
def clean():
    reset()
    yield
    reset()


def set_ann_timeout(monkeypatch, milliseconds: int) -> None:
    settings = search.get_settings().model_copy(
        update={"ann_statement_timeout_ms": milliseconds}
    )
    monkeypatch.setattr(search, "get_settings", lambda: settings)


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
        set_ann_timeout(monkeypatch, 50)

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


def test_a_queued_request_may_wait_as_long_as_one_statement_may_run(monkeypatch):
    """A cold scan takes 5-10 s, so a shorter wait refuses requests it need not."""
    waits = []

    async def record(awaitable, timeout):
        waits.append(timeout)
        return await awaitable

    stub_db(monkeypatch)
    monkeypatch.setattr(search.asyncio, "wait_for", record)
    asyncio.run(search._nearest_by_vector("[0.1]", 8, None, "C1"))

    assert waits == [search.get_settings().ann_statement_timeout_ms / 1000]
    assert waits[0] > 10


def stub_embedder(monkeypatch) -> list[tuple[bytes, str]]:
    calls: list[tuple[bytes, str]] = []

    class FakeEmbedder:
        async def embed_image(self, data, mime_type="image/jpeg"):
            calls.append((data, mime_type))
            return [0.1] * search.get_settings().embedding_dim

    monkeypatch.setattr(search, "get_embedder", FakeEmbedder)
    return calls


def post_image(client, data: bytes, mime_type: str = "image/png"):
    return client.post("/api/search/image", files={"file": ("label.png", data, mime_type)})


def test_retrying_a_refused_image_search_does_not_embed_again(client, monkeypatch):
    counts = stub_db(monkeypatch)
    calls = stub_embedder(monkeypatch)

    with monkeypatch.context() as busy:
        set_ann_timeout(busy, 10)
        busy.setattr(search, "_ann_gate", asyncio.Semaphore(0))
        refused = post_image(client, b"artwork")
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) >= 1
    assert counts["transactions"] == 0

    assert post_image(client, b"artwork").status_code == 200
    assert counts["transactions"] == 1
    assert len(calls) == 1


def test_different_uploads_are_embedded_separately(client, monkeypatch):
    stub_db(monkeypatch)
    calls = stub_embedder(monkeypatch)
    for data, mime_type in ((b"one", "image/png"), (b"two", "image/png"), (b"one", "image/jpeg")):
        assert post_image(client, data, mime_type).status_code == 200
    assert calls == [(b"one", "image/png"), (b"two", "image/png"), (b"one", "image/jpeg")]


def test_a_cached_image_still_counts_against_the_limit(client, monkeypatch):
    stub_db(monkeypatch)
    stub_embedder(monkeypatch)
    monkeypatch.setattr(search, "_limiter", search.SlidingWindowLimiter(2, 60))
    assert [post_image(client, b"artwork").status_code for _ in range(3)] == [200, 200, 429]


def test_the_image_vector_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(search, "_QUERY_VECTOR_CACHE_SIZE", 2)
    for key in ("a", "b", "c"):
        search._vector_put(search._image_vector_cache, key, key)
    assert list(search._image_vector_cache) == ["b", "c"]
