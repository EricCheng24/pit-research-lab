"""Lossless local-file custody projection for the TWSE Dataset 18415 CSV."""

import csv
import io
import re
from codecs import BOM_UTF8
from dataclasses import dataclass
from datetime import date, time
from hashlib import sha256
from typing import Literal

from .twse import LIMIT, SnapshotError, require

DATASET = "TWSE-18415"
SOURCE = "https://mopsfin.twse.com.tw/opendata/t187ap04_L.csv"
PARSER_VERSION = "twse-disclosure-csv-v1"
MAX_ROWS = 2_000
MAX_FIELD = 32_768
HEADERS = (
    "出表日期",
    "發言日期",
    "發言時間",
    "公司代號",
    "公司名稱",
    "主旨",
    "符合條款",
    "事實發生日",
    "說明",
)
# csv.reader(strict=True) also accepts literal quotes in an unquoted field.
# Recognize the envelope first to reject that corruption without altering text.
_TOKEN = re.compile(r'(?:"(?:[^"]++|"")*+"|[^",\r\n]*+)(,|\r?\n|\Z)')
Status = Literal["INTERPRETED", "MISSING", "INVALID", "UNRESOLVED"]


@dataclass(frozen=True)
class Reading[T: (date, time)]:
    value: T | None
    status: Status


@dataclass(frozen=True)
class DisclosureRow:
    ordinal: int
    first_line: int
    last_line: int
    fields: tuple[str, ...]
    report_date: Reading[date]
    reported_date: Reading[date]
    reported_time: Reading[time]
    event_date: Reading[date]


@dataclass(frozen=True)
class DisclosureSnapshot:
    raw: bytes
    rows: tuple[DisclosureRow, ...]

    @property
    def digest(self) -> str:
        return sha256(self.raw).hexdigest()


def _roc_date(token: str) -> Reading[date]:
    if token == "":
        return Reading(None, "MISSING")
    if not re.fullmatch(r"[0-9]{7}", token):
        return Reading(None, "UNRESOLVED")
    year = int(token[:3])
    try:
        if year:
            return Reading(date(year + 1911, int(token[3:5]), int(token[5:])), "INTERPRETED")
    except ValueError:
        pass
    return Reading(None, "INVALID")


def _clock(token: str) -> Reading[time]:
    if token == "":
        return Reading(None, "MISSING")
    if not re.fullmatch(r"[0-9]{6}", token):
        return Reading(None, "UNRESOLVED")
    try:
        return Reading(time(int(token[:2]), int(token[2:4]), int(token[4:])), "INTERPRETED")
    except ValueError:
        return Reading(None, "INVALID")


def parse_disclosure(raw: bytes) -> DisclosureSnapshot:
    """Validate the complete CSV envelope and retain every logical row occurrence."""
    require(type(raw) is bytes, "CSV_BYTES_REQUIRED")
    require(0 < len(raw) <= LIMIT and raw.startswith(BOM_UTF8), "A11_CSV_SIZE_OR_BOM")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeError:
        raise SnapshotError("A11_CSV_ENCODING") from None
    require("\x00" not in text, "A11_CSV_ENCODING")
    start = 0
    while start < len(text):
        token = _TOKEN.match(text, start)
        if token is None:
            raise SnapshotError("A11_CSV_QUOTING")
        require(token.start(1) - start <= 2 * MAX_FIELD + 2, "A11_CSV_FIELD_LIMIT")
        start = token.end()
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    rows = []
    try:
        require(tuple(next(reader, ())) == HEADERS, "A11_CSV_HEADER")
        previous_line = reader.line_num
        for ordinal, values in enumerate(reader, 1):
            require(ordinal <= MAX_ROWS, "A11_CSV_ROW_LIMIT")
            require(len(values) == len(HEADERS), "A11_CSV_WIDTH")
            require(all(len(field) <= MAX_FIELD for field in values), "A11_CSV_FIELD_LIMIT")
            rows.append(
                DisclosureRow(
                    ordinal,
                    previous_line + 1,
                    reader.line_num,
                    tuple(values),
                    _roc_date(values[0]),
                    _roc_date(values[1]),
                    _clock(values[2]),
                    _roc_date(values[7]),
                )
            )
            previous_line = reader.line_num
    except csv.Error:
        raise SnapshotError("A11_CSV_STRUCTURE") from None
    return DisclosureSnapshot(raw, tuple(rows))
