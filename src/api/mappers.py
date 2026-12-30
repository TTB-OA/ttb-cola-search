"""Translate raw database rows into the shape the UI expects."""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

from pydantic.alias_generators import to_camel

from .config import API_PREFIX
from .models import (
    ColaDetail,
    ColaSummary,
    GeoLocation,
    ImageItem,
    ImageRef,
    PermitRef,
    ProcessingStatus,
    Qualification,
)

# Materialised, indexed search surface. vw_colas is still the upstream source
# that maintains it, but the API never reads the view directly.
SEARCH_TABLE = "cola_search"
# Expression GIN indexes on search_tsv restricted to the record weights (A-C)
# and the label weight (D). Named here because the search predicates are only
# index-served when they exist, so /health probes for them like a table.
SEARCH_RECORD_INDEX = "cola_search_tsv_record_idx"
SEARCH_LABEL_INDEX = "cola_search_tsv_label_idx"
# HNSW index on image_feature_vector::halfvec that every ANN query orders by.
IMAGE_VECTOR_INDEX = "cola_images_image_vector_halfvec_hnsw_idx"
# The jsonb rollups (permits, qualifications, images, analyses, OCR text) live
# here, one row per COLA, so cola_search itself stays narrow enough for its
# heap fetches to be cheap. Joined on the primary key where a page needs them.
DETAIL_TABLE = "cola_search_detail"
# Still maintained upstream, but the label OCR is also folded into
# cola_search.search_tsv at weight D, which is what the API searches now.
OCR_TABLE = "cola_search_ocr"
# Refresh queue drained by the materialisation job; its depth is how far the
# search surface currently trails the source tables.
DIRTY_TABLE = "cola_search_dirty"
# Materialised map surface: one row per COLA per geocoded location, so a COLA
# with several permits appears once per premise. Maintained from the geolocation
# provenance tables by the same pipeline that maintains cola_search.
MAP_TABLE = "cola_map_search"
MAP_DIRTY_TABLE = "cola_map_dirty"
# Covering btree (location_role, latitude, longitude) INCLUDE (filter columns)
# that heat mode aggregates from as an index-only scan. Optional like the map
# surface itself: without it heat queries fall back to the GiST path, which
# cannot finish a national viewport inside the statement timeout.
MAP_HEAT_INDEX = "cola_map_search_heat_idx"
# Pipeline coverage by calendar year of completed_date, rebuilt whole by the
# same job that maintains cola_search.
COVERAGE_TABLE = "cola_coverage_year"
# One indexed row per permit, rebuilt whole by the same job. Replaces the
# per-request roll-up of cola_permits that used to back the typeahead.
PERMIT_TABLE = "cola_permit_search"

# Columns needed to build a ColaSummary. Selected explicitly so list and
# vector queries never drag along the large jsonb rollups (images,
# analyses, analysis_items, ocr_text).
SUMMARY_COLUMN_LIST: tuple[str, ...] = (
    "cola_id",
    "permit_num",
    "serial_num",
    "brand_name",
    "fanciful_name",
    "origin",
    "origin_code",
    "origin_flag",
    "class_type",
    "class_type_code",
    "ttb_ct_description",
    "ct_commodity",
    "ct_source",
    "status",
    "completed_date",
    "applicant_name",
    "primary_permit_id",
    "primary_permit_name",
    "primary_permit_city_addr",
    "primary_permit_state_addr",
    "submtr_frst_name",
    "submtr_last_name",
)

# Additional columns the detail endpoint needs on top of the summary set.
DETAIL_COLUMN_LIST: tuple[str, ...] = SUMMARY_COLUMN_LIST + (
    "status_code",
    "received_code",
    "received_description",
    "final_status_flg",
    "bottle_capacity",
    "for_sale_in",
    "vendor_code",
    "formula",
    "appellation",
    "source_of_product",
    "type_of_product",
    "application_type",
    "exemption_state",
    "resubmission_ttb_id",
    "application_date",
    "issued_date",
    "expiration_date",
    "mailing_address",
    "form_mailing_address",
    "applicant_phone",
    "applicant_fax",
    "applicant_email",
    "container_text",
    "applicant_signature",
    "printed_name",
    "ttb_signed",
    "wine_vintage",
    "net_contents",
    "alcohol_content",
    "grape_varietal",
    "parsed_qualifications",
    "submitter_id",
    "tel_no",
    "fax_no",
    "cola_details_url",
    "cola_form_url",
    # Pipeline-stage rollups, surfaced so the UI can say what has not been run
    # rather than showing an empty field.
    "detail_scraped_on",
    "image_success_count",
    "analysis_count",
    "image_vector_count",
)

# Rollups the detail endpoint reads from cola_search_detail.
DETAIL_JSON_COLUMN_LIST: tuple[str, ...] = ("permits", "qualifications", "grape_varietals")

# Form fields scan_extract reads off a paper COLA's scanned sheet, keyed by the
# name its reading stores them under, mapped to the cola_search column (and so
# the ColaDetail field) that shows them.
SCAN_FIELD_COLUMNS: dict[str, str] = {
    "source_of_product": "source_of_product",
    "type_of_product": "type_of_product",
    "application_type": "application_type",
    "exemption_state": "exemption_state",
    "resubmission_ttb_id": "resubmission_ttb_id",
    "application_date": "application_date",
    "issued_date": "issued_date",
    "expiration_date": "expiration_date",
    "formula_num": "formula",
    "appellation": "appellation",
    "applicant_phone": "applicant_phone",
    "applicant_email": "applicant_email",
    "printed_name": "printed_name",
    "container_text": "container_text",
    "applicant_signature": "applicant_signature",
    "ttb_signed": "ttb_signed",
}


def select_columns(columns: tuple[str, ...], alias: str | None = None) -> str:
    """Render a column tuple as a SELECT list, optionally table-qualified."""
    prefix = f"{alias}." if alias else ""
    return ", ".join(f"{prefix}{c}" for c in columns)


SUMMARY_COLUMNS = select_columns(SUMMARY_COLUMN_LIST)
DETAIL_COLUMNS = select_columns(DETAIL_COLUMN_LIST)

# vw_colas.ct_commodity code -> UI commodity label
COMMODITY_LABEL = {
    "wine": "Wine",
    "beer": "Malt Beverage",
    "distilled_spirits": "Distilled Spirits",
    "unknown": "Other",
}
# UI commodity label -> ct_commodity code (for filtering)
COMMODITY_CODE = {v: k for k, v in COMMODITY_LABEL.items()}

# vw_colas.ct_source code -> UI source label
SOURCE_LABEL = {"domestic": "Domestic", "import": "Imported", "unknown": "Imported"}
SOURCE_CODE = {"Domestic": "domestic", "Imported": "import"}

# Items 14a-d of TTB F 5100.31. The form is a multi-select, so application_type
# holds the checked items joined by APPLICATION_TYPE_SEP; a filter matches one
# component rather than the whole string. There is no reference table for these
# — the four options are fixed by the form, so the vocabulary is held here.
APPLICATION_TYPE_SEP = " | "
APPLICATION_TYPES = (
    "CERTIFICATE OF LABEL APPROVAL",
    "CERTIFICATE OF EXEMPTION FROM LABEL APPROVAL",
    "DISTINCTIVE LIQUOR BOTTLE APPROVAL",
    "RESUBMISSION AFTER REJECTION",
)


def commodity_label(code: str | None) -> str:
    return COMMODITY_LABEL.get((code or "").lower(), "Other")


def source_label(code: str | None) -> str:
    return SOURCE_LABEL.get((code or "").lower(), "Imported")


def image_face(img_type: str | None) -> str:
    return (img_type or "other").strip().lower()


# A paper COLA's scan of the whole form stays visible only until scan_extract has
# cut its labels out into rows of their own (source_file_name points back at the
# sheet); after that the crops stand in for it. Written to stay true for a LEFT
# JOIN miss, where image_role is NULL.
def visible_image_sql(alias: str) -> str:
    return (
        f"({alias}.image_role <> 'form_scan' OR NOT EXISTS ("
        f"SELECT 1 FROM cola_images cut WHERE cut.cola_id = {alias}.cola_id "
        f"AND cut.source_file_name = {alias}.file_name AND cut.blob_name IS NOT NULL))"
    )


# Fallback display order for label artwork: the brand/keg-collar face first, then
# the back, then everything else. cola_images.img_type stores "Brand (front) or keg
# collar" as a single value, so these match on substrings rather than equality. strpos
# rather than LIKE, since psycopg reads '%' in a parameterised query as a placeholder.
def image_type_rank_sql(alias: str | None = None) -> str:
    col = f"{alias}.img_type" if alias else "img_type"
    return (
        "CASE "
        f"WHEN strpos(upper(coalesce({col},'')), 'FRONT') > 0 "
        f"OR strpos(upper(coalesce({col},'')), 'KEG') > 0 THEN 0 "
        f"WHEN strpos(upper(coalesce({col},'')), 'BACK') > 0 THEN 1 "
        "ELSE 2 END"
    )


IMAGE_TYPE_RANK_SQL = image_type_rank_sql()


def face_rank(face: str | None) -> int:
    """Python mirror of IMAGE_TYPE_RANK_SQL, applied to an `image_face()` value."""
    f = (face or "").lower()
    if "front" in f or "keg" in f:
        return 0
    if "back" in f:
        return 1
    return 2


# --- Visual-interest ordering ------------------------------------------------
# vw_colas scores every image on aspect ratio, OCR text density and image-vs-text
# embedding distance, then rolls the winner up to cola_search as a scalar column
# and the per-image detail into the `images` jsonb. cola_images itself carries no
# score, so both have to be joined back on.


def visual_interest_hero_join_sql(alias: str, search_alias: str = "vi_hero") -> str:
    """Join only the cheap scalar hero column; avoids detoasting `images`."""
    return (
        f"LEFT JOIN {SEARCH_TABLE} {search_alias} "
        f"ON {search_alias}.cola_id = {alias}.cola_id"
    )


def visual_interest_join_sql(
    alias: str,
    search_alias: str = "vi_hero",
    out: str = "vi",
    detail_alias: str = "vi_detail",
) -> str:
    """Join the per-image scores back out of the `images` rollup."""
    return (
        f"{visual_interest_hero_join_sql(alias, search_alias)} "
        f"LEFT JOIN {DETAIL_TABLE} {detail_alias} "
        f"ON {detail_alias}.cola_id = {alias}.cola_id "
        "LEFT JOIN LATERAL ("
        "SELECT (e ->> 'visual_interest_score')::float8 AS visual_interest_score, "
        "(e ->> 'visual_interest_rank')::int AS visual_interest_rank, "
        "(e ->> 'visual_interest_aspect_ratio_score')::float8 AS aspect_ratio_score, "
        "(e ->> 'visual_interest_text_density_score')::float8 AS text_density_score, "
        "(e ->> 'visual_interest_embedding_distance_score')::float8 "
        "AS embedding_distance_score "
        "FROM jsonb_array_elements("
        f"CASE WHEN jsonb_typeof({detail_alias}.images) = 'array' "
        f"THEN {detail_alias}.images ELSE '[]'::jsonb END"
        ") AS e "
        f"WHERE e ->> 'file_name' = {alias}.file_name LIMIT 1"
        f") {out} ON TRUE"
    )


def hero_first_sql(alias: str, search_alias: str = "vi_hero") -> str:
    """Sort key that pins the upstream visual-interest winner to the front.

    `false` sorts before `true`, so the matching row leads; when the column is
    NULL every row compares equal and the remaining keys decide.
    """
    return (
        f"({alias}.file_name IS DISTINCT FROM "
        f"{search_alias}.image_visual_interest_best_file_name)"
    )


# Non-wine labels lead with the brand/keg face regardless of score, except when
# that face is a narrow text strip and another image is clearly the artwork
# (e.g. a tall 195x821 mandatory-text strip filed as the brand label next to a
# wide back label carrying only the logo). Both guards are needed: strip-shaped
# fronts alone flip brand strips onto government-warning backs with near-equal
# scores, and a score gap alone flips square fronts whose curved text inflates
# the OCR density penalty. At aspect >= 3 the aspect sub-score is 0, so a strip
# scoring 0 had no OCR/embedding signal at all and is never demoted.
STRIP_ASPECT_RATIO = 3.0
STRIP_FRONT_SCORE_GAP = 25.0


def strip_front_sql(alias: str) -> str:
    """Front image shaped like a narrow text strip."""
    return (
        f"greatest({alias}.width_px, {alias}.height_px) "
        f">= {STRIP_ASPECT_RATIO} * least({alias}.width_px, {alias}.height_px)"
    )


def own_visual_interest_score_sql(alias: str) -> str:
    """This image's score read straight from the detail rollup (one PK lookup)."""
    return (
        "(SELECT (e ->> 'visual_interest_score')::float8 "
        f"FROM {DETAIL_TABLE} sd, jsonb_array_elements("
        "CASE WHEN jsonb_typeof(sd.images) = 'array' THEN sd.images ELSE '[]'::jsonb END"
        f") e WHERE sd.cola_id = {alias}.cola_id "
        f"AND e ->> 'file_name' = {alias}.file_name LIMIT 1)"
    )


def image_display_order_sql(
    alias: str, search_alias: str = "vi_hero", out: str | None = "vi"
) -> str:
    """Sort key for label artwork images.

    For wine, visual interest (hero image and visual interest score) takes precedence,
    falling back to image type rank and file name.
    For non-wine (beer, distilled spirits, other), image type rank (Brand front/keg collar
    first, back second, other third) takes precedence, with ties broken by visual interest
    hero, score, and file name. A strip-shaped front the hero beats by
    STRIP_FRONT_SCORE_GAP drops to the back tier so the hero can lead.
    """
    type_rank = image_type_rank_sql(alias)
    is_wine = f"coalesce(lower({search_alias}.ct_commodity), '') = 'wine'"
    own_score = f"{out}.visual_interest_score" if out else own_visual_interest_score_sql(alias)
    # Nested CASE so the rollup lookup only runs for the rare strip-shaped front.
    demoted = (
        f"CASE WHEN ({own_score}) > 0 AND "
        f"{search_alias}.image_visual_interest_best_score - ({own_score}) "
        f">= {STRIP_FRONT_SCORE_GAP} THEN 1 ELSE 0 END"
    )
    tier = (
        f"CASE WHEN {is_wine} THEN 0 "
        f"WHEN {type_rank} = 0 AND {strip_front_sql(alias)} THEN {demoted} "
        f"ELSE {type_rank} END"
    )

    keys = [tier, hero_first_sql(alias, search_alias)]
    if out:
        keys.append(f"{out}.visual_interest_score DESC NULLS LAST")
    keys.append(type_rank)
    keys.append(f"{alias}.file_name")
    return ", ".join(keys)


def image_url(cola_id: str, file_name: str) -> str:
    return f"{API_PREFIX}/colas/{quote(str(cola_id), safe='')}/images/{quote(file_name)}"


def thumb_url(cola_id: str) -> str:
    return f"{API_PREFIX}/colas/{quote(str(cola_id), safe='')}/images/primary"


def submitter_name(row: Mapping[str, Any]) -> str | None:
    name = " ".join(
        part
        for part in (row.get("submtr_frst_name"), row.get("submtr_last_name"))
        if part and part.strip()
    ).strip()
    return name or None


def permit_from_json(entry: dict[str, Any]) -> PermitRef:
    street = " ".join(
        part.strip()
        for part in (entry.get("permit_frst_strt_addr"), entry.get("permit_secnd_strt_addr"))
        if part and part.strip()
    )
    zip_code = (entry.get("permit_zip_addr") or "").strip()
    zip4 = (entry.get("permit_zip4_addr") or "").strip()
    return PermitRef(
        permit_id=entry.get("permit_id"),
        primary=bool(entry.get("primary_permit_flg")),
        name=entry.get("permit_name"),
        address=street or None,
        city=entry.get("permit_city_addr"),
        state=entry.get("permit_state_addr"),
        postal_code=(f"{zip_code}-{zip4}" if zip_code and zip4 else zip_code or None),
        country=entry.get("permit_cntry_addr"),
    )


def summary_from_row(row: Mapping[str, Any], score: float | None = None) -> ColaSummary:
    cola_id = str(row["cola_id"])
    # Vector queries carry the nearest image forward; show that one rather than the
    # record's default face, so the thumbnail is the artwork that matched.
    matched_file = row.get("matched_file")
    return ColaSummary(
        id=cola_id,
        ttb_id=cola_id,
        serial=row.get("serial_num"),
        brand=row.get("brand_name"),
        fanciful=row.get("fanciful_name"),
        category=commodity_label(row.get("ct_commodity")),
        class_type=row.get("class_type"),
        class_sub=row.get("ttb_ct_description"),
        origin=row.get("origin"),
        origin_group=source_label(row.get("ct_source")),
        origin_flag=row.get("origin_flag"),
        status=row.get("status"),
        approval_date=row.get("completed_date"),
        permit=row.get("permit_num"),
        permit_id=row.get("primary_permit_id"),
        permit_name=row.get("primary_permit_name"),
        permit_city=row.get("primary_permit_city_addr"),
        permit_state=row.get("primary_permit_state_addr"),
        applicant=row.get("applicant_name") or row.get("brand_name"),
        submitter=submitter_name(row),
        thumb_url=image_url(cola_id, matched_file) if matched_file else thumb_url(cola_id),
        matched_file=matched_file,
        score=score,
    )


_INCHES_WH = re.compile(
    r"(\d+\.?\d*|\.\d+)\s*inches\s*W\s*X\s*(\d+\.?\d*|\.\d+)\s*inches\s*H", re.IGNORECASE
)


def printed_size(dimensions_txt: str | None, width_px: int | None, height_px: int | None) -> str | None:
    """The physical label size the application stated, or None when it stated none.

    The pipeline falls back to "{width_px} x {height_px}" when the form gives no
    size (nearly every label cropped from a paper scan), so text that only repeats
    the pixel size is not a print size. Wording other than the e-filed
    "3.5 inches W X 4 inches H" is passed through as written.
    """
    text = (dimensions_txt or "").strip()
    if not text or text in (f"{width_px} x {height_px}", f"{height_px} x {width_px}"):
        return None
    match = _INCHES_WH.fullmatch(text)
    if not match:
        return text
    width, height = (float(v) for v in match.groups())
    if not width or not height:
        return None
    return f"{width:g} in wide \u00d7 {height:g} in high"


def image_ref_from_row(row: dict[str, Any]) -> ImageRef:
    cola_id = str(row["cola_id"])
    file_name = row["file_name"]
    return ImageRef(
        file_name=file_name,
        face=image_face(row.get("img_type")),
        img_type=row.get("img_type"),
        url=image_url(cola_id, file_name),
        width_px=row.get("width_px"),
        height_px=row.get("height_px"),
        printed_size=printed_size(row.get("dimensions_txt"), row.get("width_px"), row.get("height_px")),
        visual_interest_score=row.get("visual_interest_score"),
        visual_interest_rank=row.get("visual_interest_rank"),
    )


def _polygon_points(raw: Any) -> list[tuple[float, float]]:
    """Accept either a flat [x1,y1,x2,y2,...] list or a list of {x, y} points."""
    if not isinstance(raw, list) or not raw:
        return []
    if isinstance(raw[0], dict):
        pts = [
            (p.get("x"), p.get("y"))
            for p in raw
            if isinstance(p, dict) and isinstance(p.get("x"), (int, float)) and isinstance(p.get("y"), (int, float))
        ]
        return [(float(x), float(y)) for x, y in pts]
    nums = [float(v) for v in raw if isinstance(v, (int, float))]
    if len(nums) < 4:
        return []
    return list(zip(nums[0::2], nums[1::2]))


def normalized_box(
    bounding_box: Any, width_px: int | None, height_px: int | None
) -> dict[str, float] | None:
    """Return {x, y, w, h} as percentages of the image, or None when unmappable.

    Document Intelligence stores {page, unit, polygon} with absolute pixel
    coordinates, which the UI cannot position without the image dimensions.
    """
    if not isinstance(bounding_box, dict):
        return None

    # Already-normalized rectangles pass straight through.
    if all(isinstance(bounding_box.get(k), (int, float)) for k in ("x", "y", "w", "h")):
        return {k: float(bounding_box[k]) for k in ("x", "y", "w", "h")}

    points = _polygon_points(bounding_box.get("polygon"))
    if not points or not width_px or not height_px:
        return None

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)

    unit = str(bounding_box.get("unit") or "pixel").lower()
    if unit != "pixel":
        return None

    def pct(value: float, extent: int) -> float:
        return round(max(0.0, min(100.0, value / extent * 100)), 3)

    x_pct = pct(x0, width_px)
    y_pct = pct(y0, height_px)
    return {
        "x": x_pct,
        "y": y_pct,
        "w": round(min(100.0 - x_pct, pct(x1 - x0, width_px)), 3),
        "h": round(min(100.0 - y_pct, pct(y1 - y0, height_px)), 3),
    }


def image_item_from_row(row: dict[str, Any]) -> ImageItem:
    return ImageItem(
        face=image_face(row.get("img_type")) if row.get("img_type") else (row.get("file_name") or "front"),
        file=row.get("file_name"),
        type=(row.get("analysis_item_type") or "text"),
        text=row.get("text") or "",
        conf=row.get("model_confidence"),
        box=normalized_box(row.get("bounding_box"), row.get("width_px"), row.get("height_px")),
        model=row.get("analysis_model"),
    )


def _item_sort_key(item: ImageItem) -> tuple[int, str, float, float]:
    box = item.box or {}
    top = box.get("y")
    left = box.get("x")
    face = item.face or ""
    return (
        face_rank(face),
        face,
        float(top) if isinstance(top, (int, float)) else float("inf"),
        float(left) if isinstance(left, (int, float)) else float("inf"),
    )


def _positive(value: Any) -> bool:
    try:
        return int(value) > 0
    except (TypeError, ValueError):
        return False


TTB_SIGNATURE_URL = "https://ttbonline.gov/colasonline/publicViewSignature.do?ttbid="


def ttb_signature_url(base: Mapping[str, Any]) -> str | None:
    """Item 20 as COLAs Online serves it; the pipeline stores only that it exists."""
    if base.get("ttb_signed") is not True:
        return None
    return TTB_SIGNATURE_URL + quote(str(base.get("cola_id") or ""), safe="")


def compact_address(value: str | None) -> str | None:
    """Drop the empty parts the view joins in, so ", ," reads as no address."""
    if not value:
        return None
    parts = [" ".join(p.split()) for p in value.split(",")]
    return ", ".join(p for p in parts if p) or None


def received_date_from_ttb_id(ttb_id: str | None) -> date | None:
    """TTB IDs open with YYJJJ, the year and day-of-year TTB received the application."""
    if not ttb_id or len(ttb_id) < 5 or not ttb_id[:5].isdigit():
        return None
    yy, day = int(ttb_id[:2]), int(ttb_id[2:5])
    # The registry's earliest IDs are from 1979.
    year = 1900 + yy if yy >= 70 else 2000 + yy
    start = date(year, 1, 1)
    received = start + timedelta(days=day - 1)
    return received if day >= 1 and received.year == year else None


def processing_from_row(base: Mapping[str, Any]) -> ProcessingStatus:
    """Which pipeline stages have actually run for this COLA.

    Everything outside the list pass is optional and backfilled over time, so
    an empty field can mean either "not in the data" or "not processed yet";
    these flags let the UI tell the two apart.
    """
    return ProcessingStatus(
        detail_loaded=base.get("detail_scraped_on") is not None,
        images_loaded=_positive(base.get("image_success_count")),
        text_analyzed=_positive(base.get("analysis_count")),
        embedded=_positive(base.get("image_vector_count")),
    )


def geocoding_state(locations: list[GeoLocation], observed: Any, selected: Any) -> str:
    """Distinguish the four reasons a COLA may have no coordinates.

    An address the geocoder rejected is a different fact from one it has not
    reached yet, and both differ from a COLA whose addresses were never queued.
    """
    if locations:
        return "located"
    if not _positive(observed):
        return "not_processed"
    if not _positive(selected):
        return "pending"
    return "no_match"


def location_from_row(row: Mapping[str, Any]) -> GeoLocation:
    return GeoLocation(
        role=str(row["location_role"]),
        source_key=row.get("source_key"),
        permit_id=row.get("permit_id"),
        permit_name=row.get("permit_name"),
        lat=float(row["latitude"]),
        lng=float(row["longitude"]),
        quality=row.get("geolocation_quality"),
        provider=row.get("geolocation_provider"),
        method=row.get("geolocation_method"),
    )


def _comparable(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def scanned_fields(
    base: Mapping[str, Any], readings: list[Mapping[str, Any]] | None
) -> list[str]:
    """camelCase detail fields whose shown value was read off a scanned paper form.

    scan_extract only fills columns that are still empty and keeps what it read
    in cola_scan_extraction.metadata (form_flags from the first read,
    fields_read.form_flags from the fields-only re-read). A stored value equal
    to one of those readings is therefore taken to be the scan's.
    """
    read: dict[str, set[Any]] = {}
    for reading in readings or []:
        for flags in (reading.get("form_flags"), reading.get("fields_read")):
            if not isinstance(flags, Mapping):
                continue
            for key, value in flags.items():
                if key in SCAN_FIELD_COLUMNS and value is not None:
                    read.setdefault(key, set()).add(_comparable(value))
    return [
        to_camel(column)
        for key, column in SCAN_FIELD_COLUMNS.items()
        if key in read
        and base.get(column) is not None
        and _comparable(base[column]) in read[key]
    ]


def detail_from_rows(
    base: dict[str, Any],
    images: list[dict[str, Any]],
    items: list[dict[str, Any]],
    locations: list[dict[str, Any]] | None = None,
    geo_status: Mapping[str, Any] | None = None,
    scan_readings: list[dict[str, Any]] | None = None,
) -> ColaDetail:
    summary = summary_from_row(base)
    varietals = [
        v["vartl_name"]
        for v in (base.get("grape_varietals") or [])
        if v.get("vartl_name")
    ]
    qualifications = [
        Qualification(
            id=q.get("ref_qualification_id"),
            text=q.get("qualification_text"),
            comment=q.get("qualification_comment_text"),
        )
        for q in (base.get("qualifications") or [])
    ]
    bottle_capacity = base.get("bottle_capacity")
    points = [location_from_row(r) for r in (locations or [])]
    processing = processing_from_row(base)
    processing.geocoding = geocoding_state(
        points,
        (geo_status or {}).get("observed_count"),
        (geo_status or {}).get("selected_count"),
    )
    return ColaDetail(
        **summary.model_dump(by_alias=False),
        class_type_code=base.get("class_type_code"),
        origin_code=base.get("origin_code"),
        received_code=base.get("received_code"),
        received_description=base.get("received_description"),
        final_status=base.get("final_status_flg"),
        net_contents=base.get("net_contents"),
        abv=base.get("alcohol_content"),
        bottle_capacity=str(bottle_capacity) if bottle_capacity is not None else None,
        mailing_address=compact_address(base.get("mailing_address")),
        source_of_product=base.get("source_of_product"),
        type_of_product=base.get("type_of_product"),
        application_type=base.get("application_type"),
        exemption_state=base.get("exemption_state"),
        resubmission_ttb_id=base.get("resubmission_ttb_id"),
        application_date=base.get("application_date"),
        received_date=received_date_from_ttb_id(summary.ttb_id),
        issued_date=base.get("issued_date"),
        expiration_date=base.get("expiration_date"),
        for_sale_in=base.get("for_sale_in"),
        vendor_code=base.get("vendor_code"),
        formula=base.get("formula"),
        appellation=base.get("appellation"),
        form_mailing_address=base.get("form_mailing_address"),
        applicant_phone=base.get("applicant_phone"),
        applicant_fax=base.get("applicant_fax"),
        applicant_email=base.get("applicant_email"),
        container_text=base.get("container_text"),
        applicant_signature=base.get("applicant_signature"),
        printed_name=base.get("printed_name"),
        ttb_signed=base.get("ttb_signed"),
        ttb_signature_url=ttb_signature_url(base),
        wine_vintage=base.get("wine_vintage"),
        grape_varietals=varietals,
        qualifications=base.get("parsed_qualifications"),
        qualification_items=qualifications,
        permits=[permit_from_json(p) for p in (base.get("permits") or [])],
        submitter_id=base.get("submitter_id"),
        submitter_phone=base.get("tel_no"),
        submitter_fax=base.get("fax_no"),
        images=[image_ref_from_row(r) for r in images],
        image_items=sorted((image_item_from_row(r) for r in items), key=_item_sort_key),
        locations=points,
        details_url=base.get("cola_details_url"),
        form_url=base.get("cola_form_url"),
        processing=processing,
        scanned_fields=scanned_fields(base, scan_readings),
    )
