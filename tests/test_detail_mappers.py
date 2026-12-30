"""Values the detail mapper derives or cleans rather than passing through."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from api.mappers import (
    compact_address,
    image_ref_from_row,
    printed_size,
    received_date_from_ttb_id,
    scanned_fields,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        (", ,", None),
        (" ,  , ", None),
        ("123 MAIN ST , LOUISVILLE, KY 40210", "123 MAIN ST, LOUISVILLE, KY 40210"),
        ("  , , KY 40210", "KY 40210"),
        ("1 A ST, , CA 90001, USA", "1 A ST, CA 90001, USA"),
    ],
)
def test_compact_address_drops_empty_parts(raw, expected):
    assert compact_address(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("  ", None),
        ("3.25 inches W X 4 inches H", "3.25 in wide \u00d7 4 in high"),
        ("00.63 inches W X 05.00 inches H", "0.63 in wide \u00d7 5 in high"),
        ("12 INCHES W X .5 INCHES H", "12 in wide \u00d7 0.5 in high"),
        ("0 inches W X 0 inches H", None),
        # The pipeline's pixel fallback, either way up, is not a print size.
        ("1000 x 1160", None),
        ("1160 x 1000", None),
        # Read off a paper form: kept as written.
        ("3 3/4 x 4 1/2", "3 3/4 x 4 1/2"),
        ("95 x 97 mm", "95 x 97 mm"),
    ],
)
def test_printed_size_is_the_stated_size_not_the_pixel_size(raw, expected):
    assert printed_size(raw, 1000, 1160) == expected


def test_image_ref_serializes_printed_size():
    row = {"cola_id": "1", "file_name": "a.jpg", "dimensions_txt": "3 inches W X 4 inches H"}
    assert image_ref_from_row(row).model_dump(by_alias=True)["printedSize"] == "3 in wide \u00d7 4 in high"


@pytest.mark.parametrize(
    ("ttb_id", "expected"),
    [
        ("12336001000052", date(2012, 12, 1)),
        ("09217001000287", date(2009, 8, 5)),
        ("79333000000001", date(1979, 11, 29)),
        ("99001000000001", date(1999, 1, 1)),
        ("24366001000001", date(2024, 12, 31)),
        ("26087001000123A", date(2026, 3, 28)),
    ],
)
def test_prefix_is_year_and_day_of_year(ttb_id, expected):
    assert received_date_from_ttb_id(ttb_id) == expected


@pytest.mark.parametrize("ttb_id", [None, "", "1234", "AB123001000001", "23366001000001", "12000001000001"])
def test_unparseable_ids_have_no_date(ttb_id):
    assert received_date_from_ttb_id(ttb_id) is None


def test_scanned_fields_are_those_matching_a_scan_reading():
    base = {
        "formula": "F-123",
        "appellation": "NAPA VALLEY",
        "application_type": "LABEL APPROVAL",
        "application_date": date(1998, 4, 2),
        "applicant_phone": "7075551234",
        "printed_name": "JANE DOE",
        "ttb_signed": False,
        "resubmission_ttb_id": "98001000000001",
    }
    readings = [
        {
            "form_flags": {
                "formula_num": "F-123",
                "application_type": "LABEL APPROVAL",
                "application_date": "1998-04-02",
                "applicant_phone": "7075550000",
                "resubmission_ttb_id": 98001000000001,
            },
            "fields_read": {"printed_name": "JANE DOE", "ttb_signed": False},
        },
    ]
    assert scanned_fields(base, readings) == [
        "applicationType",
        "resubmissionTtbId",
        "applicationDate",
        "formula",
        "printedName",
        "ttbSigned",
    ]


def test_a_value_another_source_supplied_is_not_flagged():
    base = {"appellation": "SONOMA COAST", "applicant_signature": "E-FILED"}
    readings = [{"form_flags": {"appellation": "SONOMA", "applicant_signature": "SIGNED"}}]
    assert scanned_fields(base, readings) == []


@pytest.mark.parametrize("readings", [None, [], [{"form_flags": None, "fields_read": None}]])
def test_no_scan_reading_flags_nothing(readings):
    assert scanned_fields({"appellation": "NAPA VALLEY"}, readings) == []
