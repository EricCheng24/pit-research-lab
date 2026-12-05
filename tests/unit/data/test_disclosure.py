import csv
import io
from codecs import BOM_UTF8
from datetime import date, time

import pytest

from pit_research_lab.data.disclosure import HEADERS, LIMIT, MAX_FIELD, MAX_ROWS, parse_disclosure
from pit_research_lab.data.twse import SnapshotError

NOTICE = (
    "1151205",
    "1151204",
    "090102",
    "0007",
    " 測試公司 ",
    '  公告，「甲」、"乙"  ',
    "02",
    "1160104",
    " 第一行\r\n第二行\n第三行， \t",
)


def csv_bytes(*rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow(HEADERS)
    writer.writerows(rows)
    return BOM_UTF8 + stream.getvalue().encode()


def test_a11_exact_text_locators_and_multiplicity():
    second = (*NOTICE[:5], "不同通知", *NOTICE[6:])
    long = (*NOTICE[:-1], "長" * MAX_FIELD)
    raw = csv_bytes(NOTICE, second, NOTICE, long)
    snapshot = parse_disclosure(raw)
    assert snapshot.raw == raw
    assert [row.fields for row in snapshot.rows] == [NOTICE, second, NOTICE, long]
    assert [(row.ordinal, row.first_line, row.last_line) for row in snapshot.rows] == [
        (1, 2, 4),
        (2, 5, 7),
        (3, 8, 10),
        (4, 11, 11),
    ]
    assert all(row.fields[3] == "0007" for row in snapshot.rows)


def test_a11_conservative_temporal_readings():
    raw = csv_bytes(
        NOTICE,
        ("", "1150230", "90000", *NOTICE[3:7], "20261205", " x "),
        ("0001205", "1151205", "246060", *NOTICE[3:7], "", ""),
    )
    valid, mixed, invalid = parse_disclosure(raw).rows
    assert valid.report_date.value == date(2026, 12, 5)
    assert valid.reported_date.value == date(2026, 12, 4)
    assert valid.reported_time.value == time(9, 1, 2)
    assert valid.event_date.value == date(2027, 1, 4)
    assert all(
        r.status == "INTERPRETED"
        for r in (valid.report_date, valid.reported_date, valid.reported_time, valid.event_date)
    )
    assert [
        r.status
        for r in (
            mixed.report_date,
            mixed.reported_date,
            mixed.reported_time,
            mixed.event_date,
            invalid.report_date,
            invalid.reported_time,
            invalid.event_date,
        )
    ] == ["MISSING", "INVALID", "UNRESOLVED", "UNRESOLVED", "INVALID", "INVALID", "MISSING"]
    assert mixed.reported_time.value is None and mixed.fields[2] == "90000"
    assert (
        parse_disclosure(csv_bytes(("", "", "", *NOTICE[3:]))).rows[0].reported_time.status
        == "MISSING"
    )


def test_a11_header_only_is_a_structural_empty():
    raw = csv_bytes()
    assert parse_disclosure(raw).raw == raw
    assert parse_disclosure(raw).rows == ()


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (b"", "SIZE_OR_BOM"),
        (csv_bytes()[3:], "SIZE_OR_BOM"),
        (csv_bytes() + b"\xff", "ENCODING"),
        (csv_bytes() + b"\0", "ENCODING"),
        (csv_bytes().replace("主旨".encode(), "主題".encode()), "HEADER"),
        (csv_bytes() + b'"broken', "QUOTING"),
        (csv_bytes() + b'bad"quote\r\n', "QUOTING"),
        (csv_bytes() + b'"closed"x\r\n', "QUOTING"),
        (csv_bytes() + b"a,b\r\n", "WIDTH"),
        (csv_bytes() + b"\r\n", "WIDTH"),
        (csv_bytes((*NOTICE[:-1], "字" * (MAX_FIELD + 1))), "FIELD_LIMIT"),
        (csv_bytes(*((("", "", "", "", "", "", "", "", ""),) * (MAX_ROWS + 1))), "ROW_LIMIT"),
        (BOM_UTF8 + b"0" * LIMIT, "SIZE_OR_BOM"),
    ],
)
def test_a11_rejects_invalid_envelopes_and_bounds(raw, error):
    with pytest.raises(SnapshotError, match=f"A11_CSV_{error}"):
        parse_disclosure(raw)
