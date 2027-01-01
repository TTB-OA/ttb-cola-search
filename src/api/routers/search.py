"""Vector similarity search — upload-image search, text-description search, and
per-COLA similar labels."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, cast

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from psycopg.abc import QueryNoTemplate
from psycopg.sql import SQL, Literal

from ..config import get_settings
from ..db import fetch_one, transaction_cursor
from ..embedding import EmbeddingRateLimited, get_embedder
from ..mappers import (
    COMMODITY_CODE,
    SEARCH_TABLE,
    SUMMARY_COLUMN_LIST,
    image_display_order_sql,
    select_columns,
    summary_from_row,
    visual_interest_hero_join_sql,
)
from ..models import ColaSummary, SearchResponse
from ..ratelimit import SlidingWindowLimiter, client_key
from ..vectors import to_pgvector

router = APIRouter(tags=["search"])

logger = logging.getLogger(__name__)

_limiter: SlidingWindowLimiter | None = None


def _embedding_search_limiter() -> SlidingWindowLimiter:
    """One bucket shared by every route that spends a metered embedding call."""
    global _limiter
    if _limiter is None:
        settings = get_settings()
        _limiter = SlidingWindowLimiter(
            settings.image_search_rate_limit,
            settings.image_search_rate_window_seconds,
        )
    return _limiter


_similar_limiter: SlidingWindowLimiter | None = None


def _similar_search_limiter() -> SlidingWindowLimiter:
    """Similar labels spend no embedding call, so they get their own bucket."""
    global _similar_limiter
    if _similar_limiter is None:
        settings = get_settings()
        _similar_limiter = SlidingWindowLimiter(
            settings.similar_rate_limit,
            settings.similar_rate_window_seconds,
        )
    return _similar_limiter


# Every ANN statement can hold a pooled connection for up to
# ann_statement_timeout_ms, so cap how many run at once and leave the rest of the
# pool to ordinary search and detail queries. Excess requests wait for a slot,
# holding no connection, for as long as one statement may run: a shorter wait
# would refuse requests behind a cold scan that is about to finish.
_ANN_RETRY_AFTER_SECONDS = 5
_ann_gate: asyncio.Semaphore | None = None


@asynccontextmanager
async def _ann_slot() -> AsyncIterator[None]:
    global _ann_gate
    settings = get_settings()
    if _ann_gate is None:
        _ann_gate = asyncio.Semaphore(settings.ann_max_concurrency)
    gate = _ann_gate
    try:
        await asyncio.wait_for(gate.acquire(), settings.ann_statement_timeout_ms / 1000)
    except TimeoutError:
        raise HTTPException(
            status_code=429,
            detail="Label matching is busy right now. Please try again in a few seconds.",
            headers={"Retry-After": str(_ANN_RETRY_AFTER_SECONDS)},
        ) from None
    try:
        yield
    finally:
        gate.release()


# A COLA carries several images, and the commodity filter is applied after
# de-duplication, so the ANN scan has to return more candidates than requested.
_ANN_OVERFETCH = 6

# Near-identical re-filings are folded under their best-ranked copy, so `limit`
# counts distinct artwork and the query pulls extra rows to fill the groups.
_GROUP_OVERFETCH = 3

# A text query lands outside the cloud of image vectors, so every label sits in a
# narrow, nearly equidistant band (cosine 0.64-0.92, sd 0.03). Greedy HNSW descent
# has almost no gradient to follow there and settles in a local minimum: at the old
# floor of 64 the scan lost the true 1st and 2nd nearest neighbours outright.
# 1000 is pgvector's ceiling, and the needed value scales with the corpus: 600 gave
# full recall at 80k indexed images but already dropped a true rank-3 label at 157k.
# At 1.2M it is no longer sufficient on its own — see _ANN_MIN_CANDIDATES_TEXT — and the
# next lever is the index itself (a rebuild at higher m / ef_construction).
_HNSW_EF_SEARCH = 1000

# hnsw.iterative_scan only resumes once the executor asks for more tuples than the
# first pass produced, so a candidate LIMIT at or below ef_search leaves it inert
# and recall stays at whatever the single greedy descent found. At 1.2M indexed
# vectors that costs a fifth of the true top 48 on a text query; pulling 5000
# candidates forces the scan to keep widening and recovers them for ~130 ms warm.
#
# Only text queries need this. An image or a stored label vector sits inside the
# cloud it is searched against, so the greedy descent already lands on the true
# neighbours, and the extra candidates are pure cost: on a cold cache the 5000
# pull read ~41k index pages (31 s at 1100 IOPS) where the plain overfetch read a
# few hundred.
_ANN_MIN_CANDIDATES_TEXT = 5000

# Ceiling on tuples the resumed scan may visit before it gives up.
_HNSW_MAX_SCAN_TUPLES = 200_000

# The iterative scan buffers its candidates in work_mem * scan_mem_multiplier, and
# on the 4MB default it exhausts that budget and stops long before max_scan_tuples.
_HNSW_SCAN_MEM_MULTIPLIER = 4
_ANN_WORK_MEM = "64MB"

_QUERY_VECTOR_CACHE_SIZE = 256
_query_vector_cache: OrderedDict[str, str] = OrderedDict()
# Keyed by a digest of the upload, so neither the image nor its name is retained.
_image_vector_cache: OrderedDict[str, str] = OrderedDict()

# (commodity, limit, normalised query) -> (expires_at, items)
_describe_cache: OrderedDict[tuple[str | None, int, str], tuple[float, list[ColaSummary]]] = (
    OrderedDict()
)
# (cola_id, scope, limit) -> (expires_at, items)
_similar_cache: OrderedDict[tuple[str, str, int], tuple[float, list[ColaSummary]]] = (
    OrderedDict()
)


def _cache_get(
    cache: OrderedDict[Any, tuple[float, list[ColaSummary]]], key: Any
) -> list[ColaSummary] | None:
    hit = cache.get(key)
    if hit is None:
        return None
    expires_at, items = hit
    if expires_at < time.monotonic():
        del cache[key]
        return None
    cache.move_to_end(key)
    return items


def _cache_put(
    cache: OrderedDict[Any, tuple[float, list[ColaSummary]]], key: Any, items: list[ColaSummary]
) -> None:
    settings = get_settings()
    cache[key] = (time.monotonic() + settings.describe_cache_seconds, items)
    cache.move_to_end(key)
    while len(cache) > settings.describe_cache_size:
        cache.popitem(last=False)


def cached_describe(key: tuple[str | None, int, str]) -> list[ColaSummary] | None:
    return _cache_get(_describe_cache, key)


def store_describe(key: tuple[str | None, int, str], items: list[ColaSummary]) -> None:
    _cache_put(_describe_cache, key, items)


def reset_describe_cache() -> None:
    _describe_cache.clear()
    _similar_cache.clear()


def normalize_query(text: str) -> str:
    return " ".join(text.lower().split())


def _vector_get(cache: OrderedDict[str, str], key: str) -> str | None:
    literal = cache.get(key)
    if literal is not None:
        cache.move_to_end(key)
    return literal


def _vector_put(cache: OrderedDict[str, str], key: str, literal: str) -> None:
    cache[key] = literal
    cache.move_to_end(key)
    while len(cache) > _QUERY_VECTOR_CACHE_SIZE:
        cache.popitem(last=False)


def cached_query_vector(key: str) -> str | None:
    return _vector_get(_query_vector_cache, key)


def store_query_vector(key: str, literal: str) -> None:
    _vector_put(_query_vector_cache, key, literal)


def image_vector_key(data: bytes, mime_type: str) -> str:
    return hashlib.sha256(mime_type.encode() + b"\0" + data).hexdigest()


def group_near_duplicates(
    items: list[ColaSummary], pairs: list[tuple[int, int]], limit: int
) -> list[ColaSummary]:
    """Mark each item near-identical to an earlier group lead and keep the first
    `limit` leads plus their duplicates, in rank order.

    `pairs` holds (earlier, later) indexes into `items`. Membership is tested
    against the lead only, so a chain of small differences cannot drift a group
    into unrelated artwork.
    """
    near: dict[int, set[int]] = {}
    for a, b in pairs:
        near.setdefault(b, set()).add(a)
    leads: list[int] = []
    out: list[ColaSummary] = []
    for i, item in enumerate(items):
        lead = next((j for j in leads if j in near.get(i, ())), None)
        if lead is not None:
            out.append(item.model_copy(update={"duplicate_of": items[lead].id}))
        elif len(leads) < limit:
            leads.append(i)
            out.append(item)
    return out


async def _nearest_by_vector(
    vector_literal: str,
    limit: int,
    commodity_code: str | None,
    exclude_cola_id: str | None,
    permit_num: str | None = None,
    permit_mode: str | None = None,
    min_candidates: int = 0,
) -> list[ColaSummary]:
    params: list[Any] = [vector_literal]
    filters = ["i.image_feature_vector IS NOT NULL"]
    if exclude_cola_id is not None:
        filters.append("i.cola_id <> %s")
        params.append(exclude_cola_id)
    # Same-member results are far too sparse to survive a global ANN scan, so the
    # candidate set is narrowed to the permit holder before ranking by distance.
    # The inverse case filters inside the scan too, otherwise same-member rows
    # consume the candidate budget and starve the result set.
    if permit_mode and permit_num:
        op = "IN" if permit_mode == "same" else "NOT IN"
        filters.append(
            f"i.cola_id {op} (SELECT cola_id FROM {SEARCH_TABLE} WHERE permit_num = %s)"
        )
        params.append(permit_num)
    inner_where = " AND ".join(filters)

    candidates = max(limit * _ANN_OVERFETCH, min_candidates)
    # The ORDER BY must be the bare distance operator (not an alias) for the
    # HNSW index to serve it; the literal is therefore bound twice.
    params.extend([vector_literal, candidates])

    # The expression has to match the index definition exactly. The halfvec
    # index is half the size of the full-precision one, which is what decides
    # whether a cold scan reads from cache or from disk; it is opt-in until the
    # concurrent build has finished, because until then the cast form would seq
    # scan every vector.
    settings = get_settings()
    if settings.ann_halfvec:
        dim = settings.embedding_dim
        distance = f"i.image_feature_vector::halfvec({dim}) <=> %s::halfvec({dim})"
    else:
        distance = "i.image_feature_vector <=> %s::vector"

    query = (
        f"""--sql
        WITH knn AS (
          SELECT i.cola_id, i.file_name, ({distance}) AS dist
          FROM cola_images i
          WHERE {inner_where}
          ORDER BY {distance}
          LIMIT %s
        ), best AS (
          SELECT DISTINCT ON (cola_id) cola_id, file_name, dist
          FROM knn ORDER BY cola_id, dist
        )
        SELECT {select_columns(SUMMARY_COLUMN_LIST, 'v')}, b.dist,
               b.file_name AS matched_file
        FROM best b JOIN {SEARCH_TABLE} v ON v.cola_id = b.cola_id
        """
    )
    outer: list[str] = []
    if commodity_code:
        outer.append("v.ct_commodity = %s")
        params.append(commodity_code)
    if outer:
        query += " WHERE " + " AND ".join(outer)
    query += " ORDER BY b.dist LIMIT %s"
    params.append(limit * _GROUP_OVERFETCH)

    # ef_search has to exceed the candidate LIMIT or HNSW recall collapses.
    ef_search = min(1000, max(_HNSW_EF_SEARCH, candidates))
    async with _ann_slot(), transaction_cursor() as cur:
        await cur.execute(SQL("SET LOCAL hnsw.ef_search TO {}").format(Literal(ef_search)))
        # Without this the scan stops at the first ef_search tuples, so the permit and
        # commodity filters below can starve the result set. It also lets the search
        # keep widening past a bad local minimum, which is what actually recovers the
        # top-ranked labels on a text query. relaxed_order is safe because the outer
        # query re-sorts on b.dist.
        await cur.execute(SQL("SET LOCAL hnsw.iterative_scan TO relaxed_order"))
        await cur.execute(
            SQL("SET LOCAL hnsw.max_scan_tuples TO {}").format(Literal(_HNSW_MAX_SCAN_TUPLES))
        )
        await cur.execute(
            SQL("SET LOCAL hnsw.scan_mem_multiplier TO {}").format(
                Literal(_HNSW_SCAN_MEM_MULTIPLIER)
            )
        )
        await cur.execute(SQL("SET LOCAL work_mem TO {}").format(Literal(_ANN_WORK_MEM)))
        await cur.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            [str(settings.ann_statement_timeout_ms)],
        )
        # pgvector prices an HNSW scan off ef_search, so raising it with the candidate
        # count eventually makes a sequential scan look cheaper. It is not: that plan
        # detoasts every 768-d vector in the table and takes ~30s where the index
        # answers in under one. The ANN index is always the right plan here.
        await cur.execute(SQL("SET LOCAL enable_seqscan TO off"))
        await cur.execute(cast(QueryNoTemplate, query), params)
        rows = cast(list[dict[str, Any]], await cur.fetchall())
        pairs: list[tuple[int, int]] = []
        if len(rows) > 1:
            await cur.execute(
                """--sql
                WITH m AS (
                  SELECT t.ord, i.image_feature_vector AS vec
                  FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS t(cola_id, file_name, ord)
                  JOIN cola_images i ON i.cola_id = t.cola_id AND i.file_name = t.file_name
                )
                SELECT a.ord - 1 AS a, b.ord - 1 AS b
                FROM m a JOIN m b ON a.ord < b.ord
                WHERE (a.vec <=> b.vec) <= %s
                """,
                [
                    [r["cola_id"] for r in rows],
                    [r["matched_file"] for r in rows],
                    1.0 - settings.duplicate_image_similarity,
                ],
            )
            pairs = [(int(p["a"]), int(p["b"])) for p in await cur.fetchall()]

    items = [summary_from_row(r, score=round(1.0 - float(r["dist"]), 4)) for r in rows]
    return group_near_duplicates(items, pairs, limit)


def _enforce_embedding_limit(request: Request, noun: str) -> None:
    settings = get_settings()
    retry_after = _embedding_search_limiter().check(
        client_key(request, settings.trust_forwarded_for)
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail=f"Too many {noun}. Please wait a moment and try again.",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )


def _provider_busy(exc: EmbeddingRateLimited) -> HTTPException:
    """The provider's quota, not ours: a 503 would read as "feature unavailable"."""
    retry_after = max(1, math.ceil(exc.retry_after or 15))
    return HTTPException(
        status_code=429,
        detail=(
            "Label matching is busy right now. Please try again in "
            f"{retry_after} seconds."
        ),
        headers={"Retry-After": str(retry_after)},
    )


def _check_dim(vector: list[float]) -> None:
    dim = get_settings().embedding_dim
    if len(vector) != dim:
        raise HTTPException(
            status_code=500,
            detail=(
                f"Embedding dimension {len(vector)} does not match configured "
                f"column dimension {dim}"
            ),
        )


@router.post("/search/image", response_model=SearchResponse)
async def search_by_image(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    commodity: str | None = Form(default=None),
    limit: int = Form(default=48, ge=1, le=48),
) -> SearchResponse:
    settings = get_settings()

    # Checked before the body is read, so a flood costs neither memory nor an
    # embedding call.
    _enforce_embedding_limit(request, "image searches")

    data = await file.read(settings.max_upload_bytes + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Empty image upload")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Image exceeds the maximum upload size")

    # Stored before the scan, so retrying a search that was refused or timed out
    # does not pay for a second embedding call.
    mime_type = file.content_type or "image/jpeg"
    key = image_vector_key(data, mime_type)
    vector_literal = _vector_get(_image_vector_cache, key)

    if vector_literal is None:
        try:
            embedder = get_embedder()
            vector = await embedder.embed_image(data, mime_type)
        except EmbeddingRateLimited as exc:
            logger.warning("Image embedding rate limited by the provider")
            raise _provider_busy(exc) from None
        except Exception:
            logger.exception("Image embedding failed")
            raise HTTPException(status_code=503, detail="Embedding unavailable") from None

        _check_dim(vector)
        vector_literal = to_pgvector(vector)
        _vector_put(_image_vector_cache, key, vector_literal)

    commodity_code = COMMODITY_CODE.get(commodity) if commodity else None
    items = await _nearest_by_vector(
        vector_literal, limit=limit, commodity_code=commodity_code, exclude_cola_id=None
    )
    return SearchResponse(items=items, total=len(items), page=1, page_size=limit)


@router.get("/search/describe", response_model=SearchResponse)
async def search_by_description(
    request: Request,
    q: str = Query(
        ...,
        min_length=3,
        max_length=400,
        description="Natural-language description of the label artwork.",
    ),
    commodity: str | None = Query(default=None),
    limit: int = Query(default=48, ge=1, le=48),
) -> SearchResponse:
    """Cross-modal search: the description is embedded into the same 768-d space as
    the stored label artwork, so text queries rank directly against image vectors.
    """
    _enforce_embedding_limit(request, "searches")

    text = q.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Empty description")

    # Consulted after the limiter so a cache hit cannot be used to bypass it.
    key = normalize_query(text)
    commodity_code = COMMODITY_CODE.get(commodity) if commodity else None
    cached = cached_describe((commodity_code, limit, key))
    if cached is not None:
        request.state.analytics = {"result_total": len(cached), "zero_results": not cached}
        return SearchResponse(items=cached, total=len(cached), page=1, page_size=limit)
    vector_literal = cached_query_vector(key)

    if vector_literal is None:
        try:
            embedder = get_embedder()
            # No "task:" instruction prefix here. That formatting is for text-to-text
            # retrieval; the stored image vectors were embedded raw, and prefixing the
            # query moves it out of the cross-modal regime.
            vector = await embedder.embed_text(text)
        except EmbeddingRateLimited as exc:
            logger.warning("Text embedding rate limited by the provider")
            raise _provider_busy(exc) from None
        except Exception:
            logger.exception("Text embedding failed")
            raise HTTPException(status_code=503, detail="Embedding unavailable") from None

        _check_dim(vector)
        vector_literal = to_pgvector(vector)
        store_query_vector(key, vector_literal)

    items = await _nearest_by_vector(
        vector_literal,
        limit=limit,
        commodity_code=commodity_code,
        exclude_cola_id=None,
        min_candidates=_ANN_MIN_CANDIDATES_TEXT,
    )
    store_describe((commodity_code, limit, key), items)
    request.state.analytics = {"result_total": len(items), "zero_results": not items}
    return SearchResponse(items=items, total=len(items), page=1, page_size=limit)


@router.get("/colas/{cola_id}/similar", response_model=list[ColaSummary])
async def similar_colas(
    request: Request,
    cola_id: str,
    limit: int = Query(default=12, ge=1, le=48),
    scope: str = Query(
        default="all",
        pattern="^(all|member|others)$",
        description=(
            "Restrict visually similar labels by industry member: 'member' keeps only "
            "COLAs sharing this permit number, 'others' excludes them, 'all' ignores the permit."
        ),
    ),
) -> list[ColaSummary]:
    # Checked before any database work: this route runs the same ANN scan as the
    # embedding searches, just without the embedding call.
    retry_after = _similar_search_limiter().check(
        client_key(request, get_settings().trust_forwarded_for)
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many similar-label requests. Please wait a moment and try again.",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
    # Consulted after the limiter so a cache hit cannot be used to bypass it.
    cache_key = (cola_id, scope, limit)
    cached = _cache_get(_similar_cache, cache_key)
    if cached is not None:
        return cached

    seed = await fetch_one(
        "SELECT ci.image_feature_vector::text AS vec FROM cola_images ci "
        f"{visual_interest_hero_join_sql('ci')} "
        "WHERE ci.cola_id = %s AND ci.image_feature_vector IS NOT NULL "
        f"ORDER BY {image_display_order_sql('ci', out=None)} LIMIT 1",
        [cola_id],
    )
    if seed is None or not seed.get("vec"):
        return []

    permit_num: str | None = None
    permit_mode: str | None = None
    if scope != "all":
        # permit_num is populated for every record, unlike primary_permit_id.
        row = await fetch_one(
            f"SELECT permit_num FROM {SEARCH_TABLE} WHERE cola_id = %s", [cola_id]
        )
        permit_num = (row or {}).get("permit_num")
        if not permit_num:
            return []
        permit_mode = "same" if scope == "member" else "other"

    items = await _nearest_by_vector(
        seed["vec"],
        limit=limit,
        commodity_code=None,
        exclude_cola_id=cola_id,
        permit_num=permit_num,
        permit_mode=permit_mode,
    )
    _cache_put(_similar_cache, cache_key, items)
    return items
