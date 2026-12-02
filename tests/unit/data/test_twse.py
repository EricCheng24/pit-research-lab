"""Independent historical fixture expectations with an explicit missing-amount case."""

import csv
import io
import json
from codecs import BOM_UTF8
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest

from pit_research_lab.data.twse import (
    ISSUER_HEADERS,
    REVENUE_HEADERS,
    SnapshotError,
    date_field,
    parse_snapshot,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/twse"


def file(headers, *rows):
    out = io.StringIO(newline="")
    csv.writer(out).writerows([headers, *rows])
    return BOM_UTF8 + out.getvalue().encode()


def revenue(code="000007", amount="-9", note="Fictional note"):
    return [
        "0881231",
        "08812",
        code,
        "Fictional Revenue",
        "Fictional Industry",
        amount,
        "",
        "-911",
        "0.1234567890123456789",
        "",
        "0",
        "",
        "",
        note,
    ]


def test_historical_ordered_headers():
    for header, expected in (
        (ISSUER_HEADERS, "c6e13e82494aa18aa848ef10a94d03198fbab6e61e8c39dc220465117a494787"),
        (REVENUE_HEADERS, "b0d67f1757374d058428bdffa0db456e68d01fc4214101e74715303ee0a6f0dc"),
    ):
        encoded = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
        assert sha256(encoded).hexdigest() == expected


def test_issuer_projection_preserves_independent_values_and_raw_text():
    raw = (FIXTURES / "od01-issuer.csv").read_bytes()
    parsed = parse_snapshot("OD-01", raw)
    (row,) = parsed.rows
    assert parsed.raw == raw and parsed.digest == sha256(raw).hexdigest()
    assert (row.issuer_code, row.report_date, row.incorporated, row.listed) == (
        "0027",
        date(2026, 11, 29),
        date(1946, 5, 1),
        date(1962, 2, 9),
    )
    assert dict(row.attributes) == {
        "name": "Fictional　Issuer",
        "short_name": "Fictional",
        "foreign_registration": None,
        "foreign_registration_state": "PLACEHOLDER",
        "industry_code": "03",
        "registration": "00000000",
        "statement_type": "1",
    }
    assert row.fields[28] == "　raw　"
    assert row.period_start is row.period_end is row.amount is None


def test_revenue_values_and_physical_line_ranges():
    raw = (FIXTURES / "od02-revenue.csv").read_bytes()
    rows = parse_snapshot("OD-02", raw).rows
    assert [(r.issuer_code, r.amount, r.ordinal, r.first_line, r.last_line) for r in rows] == [
        ("000007", -9, 1, 2, 3),
        ("000008", 0, 2, 4, 4),
        ("000009", None, 3, 5, 5),
    ]
    for row in rows:
        assert (row.period_start, row.period_end, row.report_date) == (
            date(1999, 12, 1),
            date(2000, 1, 1),
            date(1999, 12, 31),
        )
        assert row.fields[8] == "0.1234567890123456789"
    assert rows[0].fields[13] == 'Fictional "quoted", line\r\nsecond'
    assert date_field("1130229", roc=True) == date(2024, 2, 29)


@pytest.mark.parametrize(
    ("transform", "reason"),
    [
        (lambda raw: raw[3:], "CSV_SIZE_OR_BOM"),
        (lambda raw: raw + b"\xff", "CSV_ENCODING"),
        (lambda raw: raw + b"\x00", "CSV_ENCODING"),
        (lambda raw: raw.replace(b"\r\n", b"\r", 1), "CSV_QUOTING"),
        (lambda raw: raw.replace(b"Fictional Revenue", b'Fictional" Revenue'), "CSV_QUOTING"),
        (lambda raw: raw.replace(b"Fictional Revenue", b'"Fictional Revenue"x'), "CSV_QUOTING"),
        (lambda raw: raw.replace(b"Fictional Revenue", b'"Fictional Revenue'), "CSV_QUOTING"),
        (lambda raw: raw.replace(b"Fictional Revenue", b"Fictional, Revenue"), "CSV_WIDTH"),
        (lambda raw: raw + b"\r\n", "CSV_WIDTH"),
        (lambda raw: raw.replace(b"Fictional note", b"A" * 4097), "CSV_FIELD_LIMIT"),
        (lambda raw: raw + b"x" * (8 * 1024 * 1024), "CSV_SIZE_OR_BOM"),
    ],
)
def test_historical_envelope_refusals(transform, reason):
    with pytest.raises(SnapshotError, match=f"^{reason}$"):
        parse_snapshot("OD-02", transform(file(REVENUE_HEADERS, revenue())))


@pytest.mark.parametrize(
    ("index", "value", "reason"),
    [
        (0, "1130230", "INVALID_REPORT_DATE"),
        (0, "20261129", "INVALID_REPORT_DATE"),
        (1, "11513", "INVALID_ECONOMIC_MONTH"),
        (1, "202610", "INVALID_ECONOMIC_MONTH"),
        (2, "１２３４", "INVALID_COMPANY_CODE"),
        (2, "12345", "INVALID_COMPANY_CODE"),
        (3, "Control\x07", "INVALID_SOURCE_LABEL"),
        (5, "1.0", "INVALID_REPORTED_AMOUNT"),
        (5, "9" * 31, "INVALID_REPORTED_AMOUNT"),
        (5, "NaN", "INVALID_REPORTED_AMOUNT"),
    ],
)
def test_historical_row_refusals(index, value, reason):
    row = revenue()
    row[index] = value
    with pytest.raises(SnapshotError, match=f"^ROW_1:{reason}$"):
        parse_snapshot("OD-02", file(REVENUE_HEADERS, row))


@pytest.mark.parametrize("amount", ["-99", "0", "-0", "+001", "9" * 30, "-" + "9" * 30])
def test_exact_signed_integer(amount):
    row = parse_snapshot("OD-02", file(REVENUE_HEADERS, revenue(amount=amount))).rows[0]
    assert row.amount == int(amount)


def test_empty_reordered_oversize_and_duplicate_snapshots_refuse():
    for raw, reason in (
        (file(REVENUE_HEADERS), "CSV_EMPTY_SNAPSHOT"),
        (file(REVENUE_HEADERS[::-1], revenue()), "CSV_HEADER"),
        (file(REVENUE_HEADERS, *[revenue()] * 2001), "CSV_ROW_LIMIT"),
        (file(REVENUE_HEADERS, revenue(), revenue(amount="")), "ROW_2:DUPLICATE_LOGICAL_KEY"),
    ):
        with pytest.raises(SnapshotError, match=f"^{reason}$"):
            parse_snapshot("OD-02", raw)


def test_report_date_name_note_change_occurrence_and_preserve_version():
    original = revenue()
    changed = original.copy()
    changed[0], changed[3], changed[13] = "0890102", "Fictional changed", "Changed note"
    a, b = (parse_snapshot("OD-02", file(REVENUE_HEADERS, row)) for row in (original, changed))
    assert a.digest != b.digest
    assert a.rows[0].report_date != b.rows[0].report_date
    assert a.rows[0].version_identity("OD-02", "SYNTHETIC") == b.rows[0].version_identity(
        "OD-02", "SYNTHETIC"
    )
    assert a.rows[0].version_identity("OD-02", "SYNTHETIC") != a.rows[0].version_identity(
        "OD-02", "TWSE_REPORTED"
    )
