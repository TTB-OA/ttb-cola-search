# ttb-cola-search

Search and browse TTB Certificate of Label Approval (COLA) records — by text,
by label content, and by image similarity.

## Architecture

| Layer | Stack |
| --- | --- |
| API | FastAPI, async psycopg 3 (`src/api`) |
| Database | Azure Database for PostgreSQL + pgvector |
| SPA | React 18 + Vite (`frontend/`), plain `fetch` |
| Images | Private Azure Blob Storage, streamed through the API |
| Embeddings | Pluggable provider (Gemini by default) |
| Hosting | One container on Azure Container Apps |

Text search uses Postgres full-text (`tsvector` + GIN); image similarity uses
pgvector HNSW over 768-dimension embeddings. `gemini-embedding-2` maps text and
images into a single embedding space, so a plain-language description of label
artwork can be matched against the stored image vectors directly — that is what
`/search/describe` does, with no separate index. The container serves the built
SPA and the API from the same origin, so production needs no CORS.

Postgres and Blob Storage are reached with Entra tokens via
`DefaultAzureCredential` — a user-assigned managed identity in Azure, your
`az login` session locally. No passwords or connection strings are stored.

## Project layout

```
src/api/            FastAPI app
  main.py           app factory, lifespan, SPA mount
  config.py         pydantic-settings (env / .env)
  db.py             async pool, Entra token auth, per-connection setup
  mappers.py        column lists, row -> model mapping, reference codes
  models.py         Pydantic response models (camelCase aliases)
  ratelimit.py      in-process sliding-window limiter
  routers/          health, reference, colas, search, images
  embedding/        provider registry + implementations
frontend/           Vite SPA
infra/              Bicep for Container Apps
docs/               schema definitions (pcr_schema.dbml is the source of truth)
tests/              pytest suite
```

## Prerequisites

- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+
- Access to the Postgres database and blob container
- A Gemini API key, if image search should be enabled

## Local development

```bash
uv sync
cp .env.example .env      # fill in the values, then:
az login                  # required when POSTGRES_AUTH_METHOD=entra

uv run python run.py      # API on http://127.0.0.1:8000 (add --reload if wanted)
```

In a second shell:

```bash
cd frontend
npm install
npm run dev               # SPA on http://localhost:5173, proxies /api to :8000
```

Interactive API docs are at <http://127.0.0.1:8000/docs>.

> On Windows, always start the API through `run.py`. psycopg's async driver
> rejects the default `ProactorEventLoop`, and `run.py` installs the selector
> policy before uvicorn creates its loop. The same applies to any standalone
> script that opens the pool.

### Tests

```bash
uv run pytest
```

The suite covers the pure logic that is easy to break silently — SQL
placeholder/parameter alignment in the search filter builder, and rate-limiter
behaviour. It needs no database.

## Configuration

All settings are read from the environment or `.env` (case-insensitive). See
[`.env.example`](.env.example) for a documented starting point.

**Database**

| Variable | Default | Notes |
| --- | --- | --- |
| `POSTGRES_HOST` | — | required |
| `POSTGRES_DB` | — | required |
| `POSTGRES_USER` | — | required; the Entra principal when using token auth |
| `POSTGRES_PORT` | `5432` | `6432` when going through the built-in PgBouncer |
| `POSTGRES_PGBOUNCER` | `false` | set with port `6432`; the server pools in transaction mode, so the app applies `search_path`/`statement_timeout` per transaction and turns off server-side prepared statements |
| `POSTGRES_SCHEMA` | `public` | e.g. `pcr-dev`, `pcr-prod` |
| `POSTGRES_AUTH_METHOD` | `entra` | or `password` |
| `POSTGRES_PASSWORD` | — | ignored under `entra` |
| `POSTGRES_SSLMODE` | `verify-full` | do not weaken under token auth |
| `POSTGRES_SSLROOTCERT` | certifi bundle | |
| `POSTGRES_CONNECT_TIMEOUT` | `30` | |
| `POSTGRES_POOL_MIN` / `_MAX` | `1` / `16` | |
| `POSTGRES_STATEMENT_TIMEOUT_MS` | `15000` | per-statement ceiling; exceeding it returns HTTP 504 |

**Blob storage and embeddings**

| Variable | Default | Notes |
| --- | --- | --- |
| `BLOB_ACCOUNT_URL` / `BLOB_CONTAINER` | — | label image source |
| `EMBEDDING_PROVIDER` | `gemini` | |
| `EMBEDDING_MODEL` | `gemini-embedding-2` | |
| `EMBEDDING_DIM` | `768` | must match the `vector(n)` column |
| `GEMINI_API_KEY` | — | unset disables image and description search |

**API and limits**

| Variable | Default | Notes |
| --- | --- | --- |
| `API_TITLE` | `TTB COLA Search API` | |
| `CORS_ORIGINS` | `*` | unused in production (single-origin) |
| `SPA_DIR` | unset | path to `frontend/dist`; set in the container |
| `MAX_UPLOAD_BYTES` | `10485760` | image upload cap; over it returns HTTP 413 |
| `IMAGE_SEARCH_RATE_LIMIT` | `10` | embedding-backed searches allowed per window, per client; one bucket shared by `/search/image` and `/search/describe` |
| `IMAGE_SEARCH_RATE_WINDOW_SECONDS` | `60` | over the limit returns HTTP 429 + `Retry-After` |
| `SIMILAR_RATE_LIMIT` | `60` | `/colas/{id}/similar` requests per window, per client; a detail page makes two |
| `SIMILAR_RATE_WINDOW_SECONDS` | `60` | over the limit returns HTTP 429 + `Retry-After` |
| `ANN_MAX_CONCURRENCY` | `4` | vector-search statements running at once per replica; others wait up to 5 s, then get HTTP 429 |
| `TRUST_FORWARDED_FOR` | `true` | set `false` if not behind a trusted reverse proxy |

**Map**

| Variable | Default | Notes |
| --- | --- | --- |
| `MAP_BASEMAP_BLOB` | unset | PMTiles archive in `BLOB_CONTAINER`; unset renders the map without a basemap |
| `MAP_RATE_LIMIT` | `120` | viewport requests per window, per client — panning is chatty |
| `MAP_RATE_WINDOW_SECONDS` | `60` | over the limit returns HTTP 429 + `Retry-After` |
| `MAP_SCAN_CAP` | `20000` | rows a single viewport may aggregate; over it the total is reported as a floor |
| `MAP_IMAGE_POINT_CAP` | `250` | label pins returned per viewport in image mode |

`run.py` also honours `API_HOST` and `API_PORT`.

> The rate limiter keeps state in process, so the effective ceiling is the limit
> multiplied by the replica count. It exists to stop one client looping on the
> metered embedding call, not to enforce a precise global quota. `X-Forwarded-For`
> is only consulted when `TRUST_FORWARDED_FOR` is on, because clients can
> otherwise spoof it to reset their own bucket.

**Telemetry and analytics**

| Variable | Default | Notes |
| --- | --- | --- |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | unset | unset disables all export; Bicep injects it in Azure |
| `TELEMETRY_ENABLED` | `true` | master switch |
| `TELEMETRY_SAMPLING_RATIO` | `1.0` | traces only; analytics events are never sampled |
| `ANALYTICS_CAPTURE_QUERY_TEXT` | `true` | records keyword/describe search text and free-text filter values; `false` keeps only length and term count |
| `ANALYTICS_SALT` | `""` | salt for the fallback visitor hash; treat as a secret |
| `ANALYTICS_VISITOR_ID_ENABLED` | `true` | records a pseudonymous, 90-day browser id so the dashboard can count returning visitors once; `false` keeps only the per-tab session id (see below) |
| `ANALYTICS_DASHBOARD_ENABLED` | `false` | serves the `/analytics` page; also needs `ANALYTICS_DASHBOARD_TOKEN` |
| `ANALYTICS_DASHBOARD_TOKEN` | `""` | shared access token for the dashboard (`Authorization: Bearer`); treat as a secret |
| `LOG_ANALYTICS_WORKSPACE_ID` | unset | workspace **GUID** (`customerId`), not the resource id; Bicep injects it |
| `ANALYTICS_DASHBOARD_CACHE_SECONDS` | `900` | Log Analytics queries are billed, so results are cached per range and chart interval |
| `ANALYTICS_DASHBOARD_RATE_LIMIT` | `30` | dashboard requests per window, per client |
| `ANALYTICS_DASHBOARD_RATE_WINDOW_SECONDS` | `60` | over the limit returns HTTP 429 |

See [Analytics](#analytics) for what is collected and how to query it.


## API endpoints

All routes are mounted under `/api`.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness, embedding-provider status, and a database check that resolves the search relations through `search_path` rather than just opening a connection |
| `GET` | `/reference` | Filter vocabularies (origins, statuses, categories, permit states); cached in process for 1 hour |
| `GET` | `/coverage` | Pipeline coverage by approval year plus search-index freshness, for the `/coverage` page; cached in process for 15 minutes |
| `GET` | `/colas` | Paged, filtered, faceted search |
| `GET` | `/colas/export.csv` | The same search as a CSV download, up to 5,000 rows; `X-Export-Truncated` says whether more matched |
| `GET` | `/colas/{cola_id}` | Full COLA detail with images and label analysis |
| `GET` | `/colas/{cola_id}/similar` | Visually similar labels (pgvector ANN) |
| `GET` | `/colas/{cola_id}/images/{file_name}` | Streams a label image; `primary` resolves the front label |
| `GET` | `/map/points` | Geocoded COLAs in a viewport: binned counts in heat mode, individual labels in image mode |
| `GET` | `/map/area` | Commodity/source/origin breakdown plus a page of records for a boxed-in area |
| `GET` | `/map/basemap` | Proxies the PMTiles basemap out of private storage, honouring byte ranges (206) |
| `POST` | `/search/image` | Reverse image search from an upload |
| `GET` | `/search/describe` | Cross-modal search: a plain-language artwork description matched against label image embeddings |
| `POST` | `/events` | Collects UI interaction events from the SPA; returns 204 |
| `GET` | `/analytics/dashboard` | Aggregate usage numbers for the `/analytics` page; 404 unless enabled, 401 without the token |

Responses are camelCase. `GET /colas` accepts `q`, `ttbId`, `brand`, `fanciful`,
`applicant`, `business`, `permit`, `permitName`, `permitState`, `permitCity`,
`submitter`, `varietal`, `qualification`, `labelText`, `commodity`, `source`,
`origin`, `status`, `dateFrom`, `dateTo`, `approvedWithin`, `sort`, `page`,
`pageSize`, and `facets`. `approvedWithin=n` keeps COLAs approved in the last
`n` years, counted back from today on every request, so a saved link stays
current. `GET /colas/export.csv` takes the same filters and `sort`.
### Search behaviour

A few semantics are worth knowing before writing queries against it:

- `q` is word- and phrase-based (`websearch_to_tsquery`), not substring — `cab`
  will not match `Cabernet`. It also probes `cola_id`, `serial_num`,
  `permit_num`, and `primary_permit_id` for an exact match. `cola_id` is text
  matched verbatim: ids carry `A`/`B`/`C`/`D`/`$` suffixes, embedded spaces and
  leading zeros, so they are never treated as numbers.
- `q` also matches the label OCR in `cola_search_ocr`, so a COLA is returned when
  the term appears only on the artwork. The match is expressed as a semi-join
  over a `UNION` of per-index branches; an `OR EXISTS` against the OCR table
  collapses to a per-row subplan over a sequential scan and blows the statement
  timeout.
- `ttbId`, `permit`, and `submitter` match on **prefix**. Identifier input is
  upper-cased before comparison, since the supporting indexes compare bytes.
- `business` is the consolidated "who made this" filter the advanced form sends:
  one term matched against the applicant/permit holder name *and* as a permit or
  plant number. `applicant`, `permit`, and `permitName` remain for callers that
  want one half on its own.
- `permitName` resolves against `applicant_name` rather than
  `primary_permit_name`. The two never diverge (verified across all 4.39M rows)
  and only `applicant_name` carries a trigram index.
- `labelText` searches OCR text from the label images via `cola_search_ocr`, and
  narrows the result set to the artwork alone — use it when `q` returns too many
  record matches.
- `sort=relevance` with a `q` term puts record-field matches ahead of rows that
  match only on label OCR, then orders each group newest-first. Without `q` it is
  identical to `approvalDate`.
- With no `dateFrom` or `dateTo`, searches cover the full approval history.
- `total` is capped at 10,000. When the cap is hit, `totalIsCapped` is `true` and
  `total` should be read as a floor. `page` is capped at 500 — narrow the filters
  rather than paging deeper.
- Result ordering always includes `cola_id` as a tiebreaker, so pagination stays
  stable across ties.

### Map behaviour

- `/map/points` plots one location role at a time (`primary_premise`,
  `permit_premise`, `product_origin`). A COLA has several locations and they are
  often far apart, so mixing roles would count the same record more than once and
  make the surface unreadable.
- Heat mode bins server-side on a grid that halves with each zoom step, so a bin
  covers a constant area on screen. The bin centre is returned, not its corner.
- A viewport that crosses the antimeridian is queried as two envelopes; one wider
  than the world collapses to a single world envelope.
- Both endpoints scan at most `MAP_SCAN_CAP` rows. When that is reached, `total`
  is a floor and `totalIsCapped` is `true` — the same contract as search.
- Image mode returns at most `MAP_IMAGE_POINT_CAP` labels, preferring records that
  have an image and then the most recent.
- If `cola_map_search` does not exist, the endpoints return **503**, not an empty
  result: "not built here" and "nothing in this area" are different answers.
- Varietal filtering is gated on the surface actually carrying a `grape_varietal`
  column. The API probes for it once per process and reports the answer as
  `varietalAvailable`; the map hides the control when it is false, and an explicit
  `varietal=` is rejected with **400** rather than silently ignored. Adding the
  column upstream is all that is needed to enable it — see
  [docs/geocoding-setup.sql](docs/geocoding-setup.sql).

### Basemap

The map draws on a single [Protomaps](https://protomaps.com) PMTiles archive kept
in the same private container as the label images and read by the browser as
byte-range requests through `/api/map/basemap`. There is no tile server and no
per-tile metering; the cost is storage plus egress.

```powershell
uv run python -m scripts.provision_basemap --source <url-or-path-to.pmtiles> --fonts <glyph-dir>
```

`--fonts` mirrors a glyph directory from
[protomaps/basemaps-assets](https://github.com/protomaps/basemaps-assets) so place
labels render without calling a third-party font host. Both are optional: with no
archive the map still plots data on a blank background, and with no fonts it
renders unlabelled.

The deployed archive is world z0-10 plus CONUS (`-125,24,-66,50`) z11-13, cut from
a Protomaps daily planet build and merged. `pmtiles merge` needs disjoint inputs,
so each band is cut with `--minzoom`/`--maxzoom` rather than as overlapping
pyramids:

```powershell
pmtiles extract <planet-url> world-z10.pmtiles    --maxzoom=10
pmtiles extract <planet-url> conus-z11-12.pmtiles --bbox=-125,24,-66,50 --minzoom=11 --maxzoom=12
pmtiles extract <planet-url> conus-z13.pmtiles    --bbox=-125,24,-66,50 --minzoom=13 --maxzoom=13
pmtiles merge world-z10.pmtiles conus-z11-12.pmtiles conus-z13.pmtiles basemap.pmtiles
```

Splitting the CONUS pull by zoom band is also what makes it finish: the build CDN
resets HTTP/2 streams on multi-GB single extracts. Alaska, Hawaii and Puerto Rico
fall outside the bbox and so render at world detail; beyond z13 MapLibre overzooms.

## Data model

[`docs/pcr_schema.dbml`](docs/pcr_schema.dbml) is the source of truth.
The API reads a small number of objects:

- **`cola_search`** — a materialised, indexed copy of `vw_colas`, one row per
  COLA. Carries the generated `search_tsv` (weighted: brand/fanciful, then
  applicant/permit, then the rest), a `permits` jsonb rollup, and composite
  indexes pairing each facet column with `completed_date, cola_id`. The API never
  reads `vw_colas` directly — aggregating it per request does not scale.
- **`cola_search_ocr`** — per-COLA OCR text plus its own `ocr_tsv` GIN index,
  kept in a side table so the large text never rides along on list queries.
- **`cola_search_dirty`** — triggers on `colas` and its children push changed
  `cola_id`s here for the materialiser to drain.
- **`cola_permit_search`** — one indexed row per permit, backing the permit/business
  typeahead. Carries a trigram-indexed `names_blob` of every name the permit has
  traded under, so a former business name still matches. The API never aggregates
  `cola_permits` per request. Display fields are null until at least one of the
  permit's COLAs has been detail-filled; `cola_count` is populated either way.
- **`cola_images`** — image metadata plus `image_feature_vector` and
  `text_feature_vector` (`vector(768)`, HNSW/cosine), and the blob name used by
  the image proxy.
- **`ref_*`** — reference tables backing the `/reference` vocabularies.

Column selection is explicit (`SUMMARY_COLUMN_LIST` / `DETAIL_COLUMN_LIST` in
`mappers.py`) so list and vector queries never drag along the large jsonb
rollups or OCR text.

## Analytics

Usage and operational telemetry go to Application Insights (workspace-based, in
the same Log Analytics workspace as the container logs). There is **no browser
analytics SDK, no third-party script and no cookie** — everything is either
derived server-side or posted by the SPA to our own `POST /api/events`.

That shape was chosen deliberately. Search terms appear in the URL
(`/results?q=…`), so a page-view-based tracker would ship user-typed text to a
vendor as a side effect of the routing scheme.

**How it fits together**

| Piece | Role |
| --- | --- |
| `src/api/telemetry.py` | Configures Azure Monitor OpenTelemetry — requests, Postgres dependencies, logs |
| `src/api/analytics.py` | Shapes events; no I/O, so it is unit-testable |
| `_analytics` middleware in `main.py` | Emits one event per tracked API route |
| `src/api/routers/events.py` | Allowlisted collector for UI events the server cannot infer |
| `frontend/src/lib/analytics.js` | Batches client events, flushes on a timer and on tab hide |
| `src/api/insights.py` | Reads aggregates back out of Log Analytics for the dashboard |
| `src/api/routers/insights.py` | Serves `/api/analytics/dashboard`; caches and rate-limits |
| `frontend/src/pages/AnalyticsPage.jsx` | The unlisted `/analytics` page |

Server-derived events (`search_performed`, `detail_viewed`, `similar_requested`,
`image_search_performed`, `describe_search_performed`) need no client
cooperation, so they survive ad
blockers. Lookups the SPA makes for itself through `/api/colas` (the home
page's recently approved strip, the tour's sample record) send
`X-Client-Purpose: background` and are recorded as `background_search`: they
count toward sessions, never toward searches. Client events cover only interactions that produce no request —
opening the advanced panel, switching label faces, or following the outbound
COLA download link.

**What is recorded**

- Which filters were used (`filters_used=brand,commodity`), plus the filter
  count, sort, page, page size, and result total.
- Values for closed vocabularies (`commodity`, `source`, `origin`, `status`).
- While `ANALYTICS_CAPTURE_QUERY_TEXT` is on (the default): the keyword text
  (`query_text`), the artwork description on describe searches, and every
  free-text filter value under its parameter name (`brand`, `applicant`,
  `permit`, `labelText`, ...), each capped at 200 characters. With it off, only
  `has_query`, `query_length`, and `term_count` are kept.
- Latency, status code, and a session identifier.
- While `ANALYTICS_VISITOR_ID_ENABLED` is on (the default): a visitor id, so the
  dashboard can count a browser that comes back over several sessions once.

**What is not recorded**

- IP addresses. `DisableIpMasking` is left off in Bicep, so Azure masks them.
- Anything tying an id to a person. The session id comes from `sessionStorage`
  and dies with the tab; when the SPA cannot supply one, the fallback is a
  salted hash that becomes unlinkable as soon as `ANALYTICS_SALT` is rotated.

**Visitor ids**

The visitor id is a random UUID the SPA keeps in `localStorage` (no cookie) and
sends as `X-Client-Visitor`. It links sessions from the same browser, which
makes it multi-session measurement (OMB M-10-22 Tier 2) rather than the
single-session kind the session id is — confirm the site privacy notice
discloses it before relying on the default. Its limits:

- **It is replaced every 90 days**, matching log retention, so no id outlives
  the data it could link. A browser whose id is replaced inside the selected
  range is counted twice (old id and new), so the Visitors figure is an upper
  bound: about a third of returning browsers are double-counted on a 30-day
  range, and nearly all of them on 90 days.
- **Opting out is honoured.** A browser sending Global Privacy Control
  (`Sec-GPC: 1`) or Do Not Track (`DNT: 1`) never gets one; the server checks
  the headers too and records such a browser under its session id instead, so
  it still counts once per session but is never linked across them. Turning
  either signal on also deletes an id stored earlier.
- **Without `localStorage`** (blocked, some private windows) the browser is
  likewise counted per session.
- **Switching it off** (`ANALYTICS_VISITOR_ID_ENABLED=false`) stops recording
  at once. Every API response carries `X-Analytics-Visitor: on|off`; on `off`
  the SPA deletes its id and stops minting new ones until a response says `on`.
- **It counts browsers, not people.** One person on a laptop and a phone is two
  visitors; clearing site data starts a new id. Older events carry no visitor
  id and are left out of the count rather than guessed at, so the 90-day figure
  fills in over the three months after this ships.

Health checks and image-blob requests are excluded from tracing
(`EXCLUDED_URLS`) — the blob proxy alone is one request per thumbnail and would
dominate ingestion cost while telling us nothing.

[`docs/analytics-queries.md`](docs/analytics-queries.md) has ready-made KQL for
the search funnel, zero-result rate, filter popularity, and latency percentiles.

### Usage dashboard (`/analytics`)

Off by default. When `ANALYTICS_DASHBOARD_ENABLED` is set, the SPA serves an
aggregate dashboard at `/analytics` — headline volumes (including distinct
visitors; see [Visitor ids](#visitor-ids)), zero-result rate, filter
and sort popularity, the 50 most recent keyword searches, top keyword searches
with no results, the most recent filter values (with the result count of their
latest search) and artwork descriptions (each linking back to the search),
most-viewed records, latency percentiles per endpoint (as a table or over time),
and image-search volume. Line charts can be grouped at a finer or coarser
interval per range (6 hours or daily for 7 days, 12 hours or daily for 14 days,
daily or weekly for 30 and 90 days); weekly buckets are calendar weeks starting
Sunday 00:00 UTC, so the first and last are partial. It reads Log Analytics directly; the application database is touched
only to turn the top COLA ids into brand names.

**Searches** counts the successful first page of each search a person ran;
**Result pages** counts every successful page, so the gap between the two is
paging. Every search panel uses the same definition (`_USER_SEARCH` in
`src/api/insights.py`): failed requests and background lookups are left out,
including background lookups logged as `search_performed` before they were
marked, which are recognised by their shape.

Enabling it takes four things:

1. `ANALYTICS_DASHBOARD_ENABLED=true` (Bicep parameter `analyticsDashboardEnabled`).
2. `ANALYTICS_DASHBOARD_TOKEN` — read from the `ttb-admin-password` secret in
   Key Vault `ttb-keyvault-testing` (Bicep parameters `keyVaultName` /
   `analyticsDashboardTokenSecretName`). The Bicep wires a Key Vault reference;
   the app identity's `get` on secrets is a one-time admin grant (see the
   deployment section). To rotate, change the secret in the vault and restart
   the revision. The page prompts for it and keeps it in
   `sessionStorage`; the API expects `Authorization: Bearer <token>`.
3. `LOG_ANALYTICS_WORKSPACE_ID` — Bicep passes `logs.properties.customerId`
   automatically. This is the workspace GUID, not the ARM resource id.
4. A **Log Analytics Reader** grant for the app's managed identity. There are no
   role assignments in `infra/main.bicep`, so this is a manual step:

   ```bash
   az role assignment create \
     --assignee "$(az deployment group show -g <rg> -n <deployment> \
        --query properties.outputs.managedIdentityPrincipalId.value -o tsv)" \
     --role "Log Analytics Reader" \
     --scope "$(az deployment group show -g <rg> -n <deployment> \
        --query properties.outputs.logAnalyticsWorkspaceResourceId.value -o tsv)"
   ```

Things worth knowing before you turn it on:

- **Access is one shared token.** Without a valid `Bearer` token the API returns
  **401** (wrong guesses count against the dashboard rate limit). Rotate the
  secret to revoke everyone. For per-user sign-in, put Container Apps EasyAuth in
  front instead. Disabled deployments (or no token configured) return **404**,
  not 403, so they do not advertise the feature.
- **History is bounded by retention.** `infra/main.bicep` extends `AppEvents`,
  `AppRequests` and `AppDependencies` to `appInsightsRetentionDays` (90 by
  default). For workspace-based Application Insights the *table* retention wins,
  so without that block the 30-day workspace default would silently cap the
  90-day range.
- **"Most-viewed records" starts empty.** `detail_viewed` only began carrying
  `cola_id` in the release that added this dashboard, and the change is not
  retroactive.
- **"Failed requests" is not uptime.** No availability test is configured, so the
  panel is a request failure rate — it cannot see an outage in which the app
  never received the request. The UI labels it accordingly.
- Results are cached for `ANALYTICS_DASHBOARD_CACHE_SECONDS` per time range and
  chart interval, and only one refresh per pair runs at a time. Every miss is a billed Log Analytics
  query. Ingestion also lags a few minutes, so the newest bucket is incomplete.
- A panel whose query fails is reported in `unavailable` and rendered empty,
  never as zero. One bad panel does not fail the page.

> **Open question — DAP.** Federal public websites are generally expected to
> carry the GSA Digital Analytics Program tag (OMB M-23-22 / 21st Century IDEA).
> That is a third-party script and is *not* included here. Confirm with the web
> governance team whether this registry is in scope before launch.

## Troubleshooting

**`Psycopg cannot use the 'ProactorEventLoop'`** — the process started without
the Windows selector policy. Launch via `run.py`, or set
`asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())` before
opening the pool in a standalone script.

**Authentication failures against Postgres** — confirm `az login` (locally) and
that `POSTGRES_USER` exactly matches the Entra principal granted access. In
Azure it must equal the managed identity name, `<namePrefix>-app-id`.

**`relation "cola_search" does not exist`** — either the materialised search
tables have not been built in the target `POSTGRES_SCHEMA`, or the connecting
role lacks `USAGE` on that schema. Postgres silently drops schemas the role
cannot access from `search_path`, so a missing grant reports as a missing table.
Check with `has_schema_privilege('<role>', '<schema>', 'USAGE')`.

**`unsupported startup parameter in options: search_path`** — the app is
pointed at PgBouncer (port 6432) without `POSTGRES_PGBOUNCER=true`, or an older
build that passed the schema as a libpq startup option. Azure's built-in
PgBouncer does not expose `track_extra_parameters`, so `search_path` cannot be
sent that way; with the flag on, the app applies `search_path` and
`statement_timeout` inside the transaction that runs each query instead.

**HTTP 504 from a search** — the query exceeded
`POSTGRES_STATEMENT_TIMEOUT_MS`. Usually a filter with no supporting index;
narrow the search or check the index coverage for that column.

**HTTP 429 from image search** — the per-client rate limit. Honour the
`Retry-After` header, or raise `IMAGE_SEARCH_RATE_LIMIT`.

**HTTP 429 from image or description search naming a wait** — the embedding
provider's own quota, not ours. The SDK already retried; honour `Retry-After`
and, if it persists, raise the provider-side quota for `GEMINI_API_KEY`.

**Image or description search returns 503** — the embedding provider is
unavailable or `GEMINI_API_KEY` is unset. The underlying error is logged rather
than returned.

---

## Deployment to Azure Container Apps (GitHub Actions)

The app ships as a single container: a multi-stage build compiles the Vite SPA
(`frontend/`) and the FastAPI backend serves both the API (`/api/*`) and the
built SPA (single-origin) via `uvicorn`. At runtime it authenticates to Azure
Database for PostgreSQL (Entra token) and Blob Storage using a **user-assigned
managed identity** — no passwords or connection strings are stored. The image is
pulled from an **existing shared ACR** with the same identity (AcrPull).

### What gets created (`infra/main.bicep`)

Log Analytics workspace, Container Apps managed environment, a user-assigned
managed identity, and the Container App itself (deployed into the existing
resource group). The ACR is **not** created — an existing registry is reused.
Adjust defaults in [`infra/main.parameters.json`](infra/main.parameters.json).

### One-time setup

Both workflows log in to Azure with OIDC (`azure/login` with `client-id`), so no
client secret or registry password is stored in GitHub. Tokens are short-lived
and are only issued to jobs running in the `production` environment.

1. **GitHub environment `production`** (Settings → Environments): set
   *Deployment branches* to **Selected branches → `main`** (add required
   reviewers if you want an approval gate). This restriction is what stops a
   run on any other branch from getting Azure access.

2. **Deploy identity:** an Entra app registration (or user-assigned managed
   identity) with a federated credential for issuer
   `https://token.actions.githubusercontent.com`, subject
   `repo:TTB-OA/ttb-cola-search:environment:production`, audience
   `api://AzureADTokenExchange`. Give it only what this app needs:
   **AcrPush** on the shared ACR, plus rights to deploy this app's resources in
   the resource group and **Reader** on the Key Vault. Do not let it write Key
   Vault access policies: the vault is shared, so that would let it grant itself
   any secret in it. Do not create a client secret for it.

3. **GitHub secrets** (on the `production` environment or the repository):
   - `GEMINI_API_KEY` — embedding provider key (optional; stored as a Container
     App secret). Leave unset to disable image/vector search.
   - `ANALYTICS_SALT` — salt for pseudonymous session ids (optional).

4. **GitHub variables:**
   - `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` — the deploy
     identity from step 2 (not secrets)
   - `AZURE_RESOURCE_GROUP` — existing target resource group
     (e.g. `ttb-public-testing-resource-group`)
   - `ACR_LOGIN_SERVER` — e.g. `myregistry.azurecr.io`
   - `PG_HOST`, `PG_PORT`, `PG_SSLMODE` — Postgres connection settings
   - `PG_DATABASE`, `PG_SCHEMA` — target database and schema (e.g.
     `ttb-public-cola-registry` / `pcr-prod`)
   - `PG_USER` — Entra principal the app logs in as. **Must equal the managed
     identity name** created by the infra deploy: `<namePrefix>-app-id`
     (e.g. `ttb-pcr-app-id`).

The old `AZURE_CREDENTIALS` and `ACR_PASSWORD` secrets and the `ACR_USERNAME`
variable are no longer used: remove this repository's access to them. They are
organization-level and the ACR is shared, so before the service principal's
client secret and Contributor assignment are revoked and the ACR admin account
is rotated or disabled, confirm with their owners which other repositories and
apps still use them and move those off first. This app also keeps pulling with
the ACR admin password until *infra* is re-run, so do that after the
**Registry** (AcrPull) grant below and that re-run.

### Provision, then deploy

- **Provision (once / on infra changes):** run the **infra** workflow manually
  (Actions → *infra* → *Run workflow*). It deploys the Bicep into the existing
  resource group. The run summary prints the app URL and the managed identity
  name.

- **Grant the managed identity access** (one-time, after provisioning — the
  identity name is `<namePrefix>-app-id`, e.g. `ttb-pcr-app-id`):

  - **Postgres:** connect as an Entra admin and create a role for the identity,
    then grant it read access to the `pcr-prod` schema (this is the principal
    named in `POSTGRES_USER`).
  - **Blob:** assign **Storage Blob Data Reader** to the identity on the storage
    account / container holding the label images:

    ```bash
    az role assignment create \
      --assignee-object-id <identity principalId> --assignee-principal-type ServicePrincipal \
      --role "Storage Blob Data Reader" \
      --scope <storage account resource ID>
    ```

  - **Registry:** assign **AcrPull** to the identity on the shared ACR so the
    app can pull its image (no registry password is stored). For an app
    provisioned before this change, do this before re-running *infra*:

    ```bash
    az role assignment create \
      --assignee-object-id <identity principalId> --assignee-principal-type ServicePrincipal \
      --role AcrPull \
      --scope <ACR resource ID>
    ```

  - **Key Vault:** allow the identity to read secrets, for the `/analytics`
    dashboard password. When provisioning from scratch, the first *infra* run
    creates the identity but can fail on the Container App until this is
    granted; grant it, then re-run *infra*:

    ```bash
    az keyvault set-policy -n <key vault name> \
      --object-id <identity principalId> --secret-permissions get
    ```

- **Deploy (automatic):** pushes to `main` that touch app code trigger the
  **deploy** workflow, which builds the image, pushes it to the shared ACR
  (`az acr login`, `docker build`/`docker push`), and rolls it out
  (`az containerapp update`). You can also run it manually from `main`.

### Build/run the container locally (optional)

```bash
docker build -t ttb-cola-search .
docker run --rm -p 8000:8000 --env-file .env ttb-cola-search
# open http://localhost:8000  (SPA + API served single-origin)
```

Local runs authenticate via whatever `DefaultAzureCredential` finds (e.g. your
`az login`); in Azure it uses the user-assigned managed identity.

