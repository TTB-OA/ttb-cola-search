"""API response models. Field names serialize to camelCase to match the UI."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class ImageRef(ApiModel):
    file_name: str
    face: str
    img_type: str | None = None
    url: str
    width_px: int | None = None
    height_px: int | None = None
    # Physical label size stated on the application; None when it gave none.
    printed_size: str | None = None
    # 0-100, computed upstream in vw_colas; drives display order.
    visual_interest_score: float | None = None
    visual_interest_rank: int | None = None


class ImageItem(ApiModel):
    face: str
    file: str | None = None
    type: str
    text: str
    conf: float | None = None
    box: dict[str, Any] | None = None
    model: str | None = None


class PermitRef(ApiModel):
    permit_id: str | None = None
    primary: bool = False
    name: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None


class Qualification(ApiModel):
    id: int | None = None
    text: str | None = None
    comment: str | None = None


class ProcessingStatus(ApiModel):
    """Which enrichment passes have run for a COLA.

    Only the list pass is guaranteed; detail fill, image download, OCR and
    embedding are backfilled asynchronously, so these distinguish "absent from
    the data" from "not processed yet".
    """

    detail_loaded: bool = False
    images_loaded: bool = False
    text_analyzed: bool = False
    embedded: bool = False
    # not_processed | pending | no_match | located. Geocoding runs per address
    # rather than per COLA, so "no coordinates" has several distinct causes.
    geocoding: str = "not_processed"


class GeoLocation(ApiModel):
    """One geocoded point for a COLA.

    `role` is permit_premise, primary_premise or product_origin: a permit
    premise is a street address, a product origin is a state or country
    centroid, so the two are not interchangeable on a map.
    """

    role: str
    source_key: str | None = None
    permit_id: str | None = None
    permit_name: str | None = None
    lat: float
    lng: float
    quality: str | None = None
    provider: str | None = None
    method: str | None = None


class ColaSummary(ApiModel):
    # Verbatim TTB id: not numeric, suffixes and embedded spaces occur.
    id: str
    ttb_id: str
    serial: str | None = None
    brand: str | None = None
    fanciful: str | None = None
    category: str
    class_type: str | None = None
    class_sub: str | None = None
    origin: str | None = None
    origin_group: str
    origin_flag: str | None = None
    status: str | None = None
    approval_date: date | None = None
    permit: str | None = None
    permit_id: str | None = None
    permit_name: str | None = None
    permit_city: str | None = None
    permit_state: str | None = None
    applicant: str | None = None
    submitter: str | None = None
    thumb_url: str | None = None
    # Set only by vector search: the label image that actually matched the query,
    # which is usually not the record's default front image.
    matched_file: str | None = None
    score: float | None = None
    # Set only by vector search: id of the higher-ranked result whose matched
    # image is near-identical to this one (the same artwork filed again).
    duplicate_of: str | None = None


class ColaDetail(ColaSummary):
    class_type_code: str | None = None
    origin_code: str | None = None
    received_code: str | None = None
    received_description: str | None = None
    final_status: bool | None = None
    # Net contents and alcohol content are boxes on the pre-mid-2012 e-filed
    # form only; bottle capacity is item 14c (distinctive bottles) on the API.
    net_contents: str | None = None
    abv: str | None = None
    bottle_capacity: str | None = None
    mailing_address: str | None = None
    # Items transcribed from the certificate image rather than the API; blank
    # until the form-scrape pass has run for the record.
    source_of_product: str | None = None
    type_of_product: str | None = None
    application_type: str | None = None
    exemption_state: str | None = None
    resubmission_ttb_id: str | None = None
    application_date: date | None = None
    # Derived from the TTB ID, not scraped: its YYJJJ prefix is the receipt date.
    received_date: date | None = None
    issued_date: date | None = None
    expiration_date: date | None = None
    for_sale_in: str | None = None
    vendor_code: str | None = None
    formula: str | None = None
    appellation: str | None = None
    # Items 8a, 12, 13, 15, 17, 18, 20 as printed on the form page; the
    # API never carries them. Phone is digits only, like submitter_phone.
    form_mailing_address: str | None = None
    applicant_phone: str | None = None
    applicant_fax: str | None = None
    applicant_email: str | None = None
    container_text: str | None = None
    applicant_signature: str | None = None
    printed_name: str | None = None
    ttb_signed: bool | None = None
    ttb_signature_url: str | None = None
    wine_vintage: str | None = None
    grape_varietals: list[str] = []
    qualifications: str | None = None
    qualification_items: list[Qualification] = []
    permits: list[PermitRef] = []
    submitter_id: str | None = None
    submitter_phone: str | None = None
    submitter_fax: str | None = None
    images: list[ImageRef] = []
    image_items: list[ImageItem] = []
    locations: list[GeoLocation] = []
    details_url: str | None = None
    form_url: str | None = None
    processing: ProcessingStatus = ProcessingStatus()
    # camelCase names of the fields above whose value was machine-read off a
    # scanned paper form rather than published by TTB; may carry misreadings.
    scanned_fields: list[str] = []


class FacetBucket(ApiModel):
    value: str
    count: int


class Facets(ApiModel):
    commodity: list[FacetBucket] = []
    source: list[FacetBucket] = []
    origin: list[FacetBucket] = []
    status: list[FacetBucket] = []
    permit_state: list[FacetBucket] = []
    # Top buckets only; the long tail is left to the search form.
    class_type: list[FacetBucket] = []
    brand: list[FacetBucket] = []


class SearchResponse(ApiModel):
    items: list[ColaSummary] = []
    total: int = 0
    # True when `total` is a floor rather than an exact count: the match count
    # hit the server's cap, or the count was not run and only this page is known.
    total_is_capped: bool = False
    page: int = 1
    page_size: int = 24
    facets: Facets | None = None


class ReferenceData(ApiModel):
    categories: list[str] = []
    sources: list[str] = []
    statuses: list[str] = []
    domestic_origins: list[str] = []
    imported_origins: list[str] = []
    permit_states: list[str] = []
    # Granular TTB class/type descriptions, not the three commodity roll-ups.
    class_types: list[str] = []
    received_types: list[str] = []
    varietals: list[str] = []
    application_types: list[str] = []
    # Records per vocabulary value. Empty until computed; then values missing
    # from the map have no records.
    class_type_counts: dict[str, int] = {}
    varietal_counts: dict[str, int] = {}


class PermitSuggestion(ApiModel):
    permit_id: str
    name: str | None = None
    city: str | None = None
    state: str | None = None
    cola_count: int = 0


# ---------------------------------------------------------------------------
# Pipeline coverage
# ---------------------------------------------------------------------------
class CoverageCounts(ApiModel):
    """Records that reached each pipeline stage. Stages are cumulative."""

    # Upstream truth. Null when the pipeline never recorded an expected count
    # for the period, which is not the same as zero.
    api_count: int | None = None
    ingested_count: int = 0
    detail_count: int = 0
    image_count: int = 0
    ocr_count: int = 0
    embedding_count: int = 0
    # Geocoding is not a successor stage to embedding: it runs off the detail
    # pass, so these are not cumulative with the image stages above.
    origin_geocoded_count: int = 0
    permit_geocoded_count: int = 0
    primary_permit_geocoded_count: int = 0


class CoverageYear(CoverageCounts):
    year: int


class SearchIndexStatus(ApiModel):
    """How far the materialised search surface trails the source tables."""

    # Planner estimates (pg_class.reltuples), not exact counts: an exact count
    # of a multi-million-row table costs more than the number is worth here.
    searchable_count: int | None = None
    label_text_count: int | None = None
    # Records queued for re-materialisation, and how long the oldest has waited.
    pending_count: int = 0
    oldest_pending_at: datetime | None = None


class CompleteRange(ApiModel):
    """Oldest and newest COLAs that finished every pipeline stage.

    Both are null until at least one record has cleared detail, images, OCR and
    embedding; they are the same record when only one has.
    """

    earliest: ColaSummary | None = None
    latest: ColaSummary | None = None


class MapIndexStatus(ApiModel):
    """How far the materialised map surface trails the geocoding results."""

    # Planner estimate, as for the search surface.
    mapped_point_count: int | None = None
    pending_count: int = 0
    oldest_pending_at: datetime | None = None


class CoverageResponse(ApiModel):
    years: list[CoverageYear] = []
    totals: CoverageCounts = CoverageCounts()
    # Null when the status query failed, so the rest of the page still renders.
    search: SearchIndexStatus | None = None
    # Null when the map surface has not been built yet, or the query failed.
    map: MapIndexStatus | None = None
    # Null when the lookup failed; the rest of the page still renders.
    complete_range: CompleteRange | None = None
    # When the coverage table was last rebuilt; absent if it has never run.
    as_of: datetime | None = None


# ---------------------------------------------------------------------------
# Map
# ---------------------------------------------------------------------------
class MapHeatBin(ApiModel):
    """Points aggregated onto a server-side grid cell, at the cell centre."""

    lat: float = Field(description="Latitude of the cell centre, not of any one record.")
    lng: float = Field(description="Longitude of the cell centre, not of any one record.")
    count: int = Field(description="Records falling in the cell.")


class MapImagePoint(ApiModel):
    """One COLA pinned at a geocoded location, with its label thumbnail."""

    id: str = Field(description="COLA id.")
    lat: float
    lng: float
    brand: str | None = None
    category: str | None = Field(
        default=None, description="Commodity label: Wine, Malt Beverage, Distilled Spirits or Other."
    )
    origin: str | None = Field(default=None, description="Origin state or country.")
    approval_date: date | None = None
    thumb_url: str | None = Field(
        default=None, description="Label artwork thumbnail; null where the COLA has no image."
    )


class MapPointsResponse(ApiModel):
    mode: str = Field(description="The mode the response was produced in: `heat` or `image`.")
    role: str = Field(description="The location role the points were drawn from.")
    bins: list[MapHeatBin] = Field(default=[], description="Heat mode only; empty in image mode.")
    points: list[MapImagePoint] = Field(
        default=[], description="Image mode only; empty in heat mode."
    )
    total: int = Field(
        default=0, description="Rows the viewport actually matched, up to the scan cap."
    )
    total_is_capped: bool = Field(
        default=False,
        description=(
            "True when the scan cap was reached; `total` is then a floor and the "
            "rendered set is a sample rather than everything in view."
        ),
    )
    varietal_available: bool = Field(
        default=False,
        description=(
            "Whether the map surface carries a varietal column. The filter is "
            "offered in the UI only where it can actually be applied."
        ),
    )


class FacetGroup(ApiModel):
    """A facet bucket with its own breakdown nested underneath."""

    value: str
    count: int
    children: list[FacetBucket] = []


class MapAreaResponse(ApiModel):
    total: int = Field(default=0, description="COLA locations in the selection, up to the scan cap.")
    total_is_capped: bool = Field(
        default=False,
        description="True when the scan cap was reached; `total` and the facets are then a sample.",
    )
    permit_count: int = Field(default=0, description="Distinct permits behind those locations.")
    commodity: list[FacetBucket] = []
    source: list[FacetGroup] = Field(
        default=[],
        description=(
            "Origin nested under source: states under Domestic, countries under "
            "Imported. Flat, the two lists could not be read against each other."
        ),
    )
    class_type: list[FacetBucket] = []
    items: list[ColaSummary] = Field(
        default=[], description="One page of the COLAs in the selection, newest first."
    )


# ---------------------------------------------------------------------------
# Usage dashboard
# ---------------------------------------------------------------------------
class NamedCount(ApiModel):
    label: str
    count: int


class TimePoint(ApiModel):
    """One bucket of a time series. Extra keys vary by panel."""

    t: datetime
    values: dict[str, float] = {}


class LatencyRow(ApiModel):
    endpoint: str
    requests: int
    p50: float
    p95: float
    p99: float


class LatencySeries(ApiModel):
    """Per-endpoint percentiles over time. Point values are keyed by endpoint;
    a key is absent for a bucket in which that endpoint saw no requests."""

    endpoints: list[str] = []
    p50: list[TimePoint] = []
    p95: list[TimePoint] = []


class RecentFilterValue(ApiModel):
    """One distinct filter value, at its most recent use."""

    t: datetime
    filter: str
    value: str
    # Searches in the range that used this value.
    count: int
    # Result total of the most recent of those searches, which may also have
    # carried a keyword or other filters; None if it was not recorded.
    results: int | None = None
    # True when `results` is a lower bound rather than an exact count.
    capped: bool = False


class RecentDescribeQuery(ApiModel):
    """One distinct artwork description (per commodity), at its most recent use."""

    t: datetime
    query: str
    commodity: str | None = None
    # Result count of the most recent run; None if it was not recorded.
    results: int | None = None
    count: int = 1


class RecentQuery(ApiModel):
    t: datetime
    query: str
    # None when the event predates result counts being recorded.
    results: int | None = None
    # True when `results` is a lower bound rather than an exact count.
    capped: bool = False
    # Filter param -> value, in the same names the search URL uses.
    filters: dict[str, str] = {}
    # Omitted for the default (relevance) order.
    sort: str | None = None


class TopCola(ApiModel):
    cola_id: str
    views: int
    # Filled in from the database; absent if the record no longer resolves.
    brand_name: str | None = None
    origin: str | None = None


class DashboardPanels(ApiModel):
    """Every panel is optional: one failed query must not blank the page."""

    usage_over_time: list[TimePoint] | None = None
    zero_results_over_time: list[TimePoint] | None = None
    filter_usage: list[NamedCount] | None = None
    paging_depth: list[NamedCount] | None = None
    sort_usage: list[NamedCount] | None = None
    recent_queries: list[RecentQuery] | None = None
    zero_result_queries: list[NamedCount] | None = None
    recent_filter_values: list[RecentFilterValue] | None = None
    recent_describe_queries: list[RecentDescribeQuery] | None = None
    top_colas: list[TopCola] | None = None
    commodity_usage: list[NamedCount] | None = None
    origin_usage: list[NamedCount] | None = None
    latency: list[LatencyRow] | None = None
    latency_over_time: LatencySeries | None = None
    reliability: list[TimePoint] | None = None
    status_codes: list[NamedCount] | None = None
    image_search_over_time: list[TimePoint] | None = None
    upload_sizes: list[NamedCount] | None = None
    map_over_time: list[TimePoint] | None = None
    map_mode_usage: list[NamedCount] | None = None
    map_filter_usage: list[NamedCount] | None = None
    map_zoom_usage: list[NamedCount] | None = None


class DashboardTotals(ApiModel):
    # Successful first pages: one per search a person ran.
    searches: int = 0
    # Every successful page of search results, so paging is included.
    result_pages: int = 0
    detail_views: int = 0
    similar_requests: int = 0
    image_searches: int = 0
    sessions: int = 0
    # Distinct browsers by visitor id; see analytics_visitor_id_enabled.
    visitors: int = 0
    zero_result_rate: float = 0.0
    failure_rate: float = 0.0
    p95_ms: float = 0.0


class DashboardData(ApiModel):
    range: str
    # Width of each time-series bucket, as an interval key ("6h", "1d", "1w").
    interval: str | None = None
    # Whether new events are recording visitor ids right now.
    visitor_ids_enabled: bool = False
    generated_at: datetime
    # True when this response came from the server-side cache rather than a
    # fresh Log Analytics query.
    cached: bool = False
    totals: DashboardTotals = DashboardTotals()
    panels: DashboardPanels = DashboardPanels()
    # Panels whose query failed, so the UI can say so instead of showing zero.
    unavailable: list[str] = []
