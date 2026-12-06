"""Fixed source policy and canonical acquisition validation."""

import csv
import io
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from . import disclosure, twse

LICENSE = "https://data.gov.tw/license"
POLICY_REVISION = "twse-catalog-csv-2026-12-06"
DL_HEADER = ("終止上市日期", "公司名稱", "上市編號")
DL_VALIDATOR = "twse-delisting-csv-v1"
CONNECT_SECONDS = 5
READ_SECONDS = 8
TOTAL_SECONDS = 20


@dataclass(frozen=True)
class Source:
    name: str
    dataset: str
    title: str
    url: str
    validator: str
    native_profile: str | None
    live: bool = True

    @property
    def catalog(self) -> str:
        return f"https://data.gov.tw/dataset/{self.dataset}"

    @property
    def attribution(self) -> str:
        return f"Securities and Futures Bureau, FSC, via TWSE, {self.title}; {LICENSE}"


SOURCES: Mapping[str, Source] = MappingProxyType(
    {
        "OD-01": Source(
            "OD-01",
            "18419",
            "上市公司基本資料",
            "https://mopsfin.twse.com.tw/opendata/t187ap03_L.csv",
            twse.PARSER_VERSION,
            "OD-01",
        ),
        "OD-02": Source(
            "OD-02",
            "18420",
            "上市公司每月營業收入彙總表",
            "https://mopsfin.twse.com.tw/opendata/t187ap05_L.csv",
            twse.PARSER_VERSION,
            "OD-02",
        ),
        "A11": Source(
            "A11",
            "18415",
            "上市公司每日重大訊息",
            disclosure.SOURCE,
            disclosure.PARSER_VERSION,
            disclosure.DATASET,
        ),
        "DL-01": Source(
            "DL-01",
            "11543",
            "終止上市公司",
            "https://www.twse.com.tw/company/suspendListingCsvAndHtml?type=open_data",
            DL_VALIDATOR,
            None,
        ),
    }
)


@dataclass(frozen=True)
class DelistingSnapshot:
    fields: tuple[tuple[str, str, str], ...]
    repeated_rows: int
    ambiguous_keys: int


def parse_delistings(raw: bytes) -> DelistingSnapshot:
    """Keep all events as reported, including exact repeats and ambiguous dated keys."""
    twse.require(0 < len(raw) <= twse.LIMIT, "DL_CSV_SIZE")
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise twse.SnapshotError("DL_CSV_ENCODING") from None
    twse.require("\x00" not in text, "DL_CSV_ENCODING")
    start = 0
    while start < len(text):
        match = twse.TOKEN.match(text, start)
        if match is None:
            raise twse.SnapshotError("DL_CSV_QUOTING")
        twse.require(match.start(1) - start <= 2 * twse.FIELD_LIMIT + 2, "DL_CSV_FIELD_LIMIT")
        start = match.end()
    rows: list[tuple[str, str, str]] = []
    keys: dict[tuple[str, str], set[str]] = {}
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        twse.require(tuple(next(reader, ())) == DL_HEADER, "DL_CSV_HEADER")
        for row in reader:
            twse.require(len(rows) < twse.MAX_ROWS, "DL_CSV_ROW_LIMIT")
            twse.require(len(row) == len(DL_HEADER), "DL_CSV_WIDTH")
            token, label, code = row
            twse.date_field(token, roc=True)
            # The catalog sample contains a literal tab in one company name.
            twse.label(label.replace("\t", " "))
            twse.require(re.fullmatch("[0-9]{4}(?:[0-9]{2})?", code), "DL_INVALID_CODE")
            rows.append((token, label, code))
            keys.setdefault((token, code), set()).add(label)
    except csv.Error:
        raise twse.SnapshotError("DL_CSV_STRUCTURE") from None
    twse.require(bool(rows), "DL_EMPTY_SNAPSHOT")
    return DelistingSnapshot(
        tuple(rows),
        sum(n - 1 for n in Counter(rows).values()),
        sum(len(v) > 1 for v in keys.values()),
    )


def validate(source: Source, raw: bytes) -> dict[str, object]:
    """Return only canonical acceptance metadata, without retaining financial fields."""
    match source.name:
        case "OD-01":
            return {"record_count": len(twse.parse_snapshot("OD-01", raw).rows)}
        case "OD-02":
            return {"record_count": len(twse.parse_snapshot("OD-02", raw).rows)}
        case "A11":
            return {"record_count": len(disclosure.parse_disclosure(raw).rows)}
        case "DL-01":
            result = parse_delistings(raw)
            return {
                "record_count": len(result.fields),
                "repeated_rows": result.repeated_rows,
                "ambiguous_dated_keys": result.ambiguous_keys,
            }
        case _:
            raise twse.SnapshotError("UNKNOWN_ACQUISITION_SOURCE")
