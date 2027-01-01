"""Application configuration loaded from environment / .env."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

# All API routes are mounted under this prefix.
API_PREFIX = "/api"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Postgres -----------------------------------------------------------
    postgres_host: str
    postgres_port: int = 5432
    postgres_db: str
    postgres_schema: str = "public"
    postgres_auth_method: str = "entra"  # "entra" | "password"
    postgres_user: str
    postgres_password: str = ""
    postgres_sslmode: str = "verify-full"
    postgres_sslrootcert: str | None = None
    postgres_connect_timeout: int = 30
    postgres_pool_min: int = 1
    postgres_pool_max: int = 16
    # Set when connecting through the built-in PgBouncer of Azure Database for
    # PostgreSQL (port 6432). Its transaction pooling mode drops session state
    # between statements, so session settings move into the startup options and
    # server-side prepared statements are disabled.
    postgres_pgbouncer: bool = False
    # Ceiling on any single statement, so a runaway query cannot pin a pool slot.
    postgres_statement_timeout_ms: int = 15000
    # Shorter ceiling for the count/facet statement behind /colas. The paged rows
    # are what the user is waiting on; when the aggregate cannot finish in time
    # the response degrades to a floor total and no facets instead of a 504.
    search_count_timeout_ms: int = 5000
    # work_mem for the /colas statements. The server default (4MB) turns the
    # tsvector bitmap scans lossy and forces a heap recheck of every candidate.
    search_work_mem: str = "64MB"
    # cola_search carries GIN indexes on ts_filter(search_tsv, '{a,b,c}') and
    # ts_filter(search_tsv, '{d}') (cola_search_tsv_record_idx / _label_idx);
    # /health lists them as required. Set false only against a database that
    # lacks them: the weight-restricted predicates are then written as weighted
    # tsqueries against the plain search_tsv index, which returns every row
    # holding the lexeme and rechecks each one (22 s for "cabernet sauvignon").
    search_weight_indexes: bool = True
    # Image search reads the upload into memory before embedding it.
    max_upload_bytes: int = 10 * 1024 * 1024

    # --- Rate limiting ------------------------------------------------------
    # Image search calls a metered embedding API, so cap it per client. The
    # limiter is per replica, so the real ceiling is this times the replica count.
    image_search_rate_limit: int = 10
    image_search_rate_window_seconds: int = 60
    # Rendering a form reads every label blob and rasterises them; cheaper than
    # the embedding call, but still worth a ceiling.
    form_render_rate_limit: int = 30
    form_render_rate_window_seconds: int = 60
    # Map panning fires a viewport query per move; each one is a spatial scan.
    map_rate_limit: int = 120
    map_rate_window_seconds: int = 60
    # Similar labels run the same ANN scan as the embedding searches, without
    # the embedding call. A detail page view makes two requests.
    similar_rate_limit: int = 60
    similar_rate_window_seconds: int = 60
    # Only enable behind a reverse proxy that overwrites X-Forwarded-For;
    # otherwise clients can spoof the header and reset their own bucket.
    trust_forwarded_for: bool = True

    # --- Blob storage (label images) ---------------------------------------
    blob_account_url: str | None = None
    blob_container: str | None = None

    # --- Map ----------------------------------------------------------------
    # Rows a single viewport query may scan before it reports a floor instead.
    map_scan_cap: int = 20000
    # Pins drawn in image mode. Past a few hundred the map is unreadable and the
    # thumbnail requests, one blob read each, outweigh the query itself.
    map_image_point_cap: int = 250
    # Low-zoom heat grids are computed for the whole world once per (zoom, role,
    # filters) and clipped per viewport. A stale grid is served while it refreshes.
    map_heat_cache_seconds: int = 900
    map_heat_cache_size: int = 64
    # Cold, the national grid reads ~1.8 GB of index off a 1100 IOPS disk and
    # overruns the global timeout; the shared unfiltered grids get longer.
    map_heat_statement_timeout_ms: int = 60000
    # Build the default (unfiltered) low-zoom grids in the background at startup.
    map_heat_warm_on_startup: bool = True
    # Basemap vector tiles (PMTiles archive) in the blob container above.
    # Unset means the map page has no basemap and says so.
    map_basemap_blob: str | None = None

    # --- Embedding provider (pluggable) ------------------------------------
    embedding_provider: str = "gemini"
    embedding_model: str = "gemini-embedding-2"
    embedding_dim: int = 768
    gemini_api_key: str | None = None
    # Serve ANN queries from the halfvec(embedding_dim) expression index on
    # cola_images (cola_images_image_vector_halfvec_hnsw_idx, valid in
    # production since 2026-09-21; /health lists it as required). Half the size
    # of the full-precision index, so twice as much of it stays cached. Set
    # false only against a database without it: the cast form then has no index.
    ann_halfvec: bool = True
    # Ceiling for the ANN statement alone, above the global statement timeout.
    # A cold HNSW scan on this disk runs 5-10 s and the page has no client-side
    # timeout, so a late answer beats a 504 while the index is out of cache.
    ann_statement_timeout_ms: int = 45000
    # ANN statements allowed to run at once per replica, kept well below
    # postgres_pool_max so slow scans cannot starve every other query. Requests
    # past the cap wait up to ann_statement_timeout_ms for a slot.
    ann_max_concurrency: int = 4
    # Describe results are cached per normalised query for this long (similar
    # labels per id, scope and limit share the same TTL and size). The
    # embedding vector is already cached the same way; this saves the scan too,
    # which is the expensive half. Backfill adds labels continuously, so keep it
    # short enough that a repeated query sees them within the hour.
    describe_cache_seconds: int = 900
    describe_cache_size: int = 256
    # Cosine similarity at which two matched label images count as the same
    # artwork. Re-filed labels score ~0.97-1.0; distinct products sharing a
    # brand template sit around 0.83-0.93 (calibrated 2026-09-23).
    duplicate_image_similarity: float = 0.97

    # --- Telemetry / analytics ---------------------------------------------
    # Absent connection string == telemetry disabled, which is what local dev
    # and the test suite rely on. Never fail startup over telemetry.
    applicationinsights_connection_string: str | None = None
    telemetry_enabled: bool = True
    telemetry_sampling_ratio: float = 1.0
    # Records the raw text of keyword/describe searches and free-text filter
    # values on search events. Off: only length and term count are kept.
    analytics_capture_query_text: bool = True
    # Salt for hashing the client address when no client-supplied session id is
    # present. Rotate to break linkability across deployments.
    analytics_salt: str = ""
    # Records a pseudonymous visitor id that outlives the tab, so the dashboard
    # can count distinct browsers across sessions. The SPA keeps it in
    # localStorage and replaces it every 90 days; Global Privacy Control and Do
    # Not Track are honoured. Off: events carry only the session id, and the SPA
    # deletes any stored visitor id on its next API response and stops making
    # new ones until a response says they are back on.
    analytics_visitor_id_enabled: bool = True

    # --- Usage dashboard ----------------------------------------------------
    analytics_dashboard_enabled: bool = False
    # Shared secret sent as `Authorization: Bearer <token>`. Empty == dashboard off.
    analytics_dashboard_token: str = ""
    # Log Analytics workspace GUID (customerId). Not carried by the App Insights
    # connection string, so it is passed separately.
    log_analytics_workspace_id: str | None = None
    # Dashboard numbers move slowly and every miss costs a Log Analytics query.
    analytics_dashboard_cache_seconds: int = 900
    # Per panel query attempt (one retry); a slower panel is reported unavailable.
    analytics_panel_timeout_seconds: int = 10
    analytics_dashboard_rate_limit: int = 30
    analytics_dashboard_rate_window_seconds: int = 60

    # --- API ----------------------------------------------------------------
    api_title: str = "TTB COLA Search API"
    cors_origins: str = "*"
    # Directory of the built Vite SPA (dist). When set and present, FastAPI
    # serves the SPA at "/" so the app runs single-origin (no CORS in prod).
    # In the container this is set to the copied build output; unset locally.
    spa_dir: str | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
