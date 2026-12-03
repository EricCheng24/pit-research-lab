"""Parse local TWSE-shaped CSV snapshots without assuming source authority."""

import csv
import io
import json
import re
import unicodedata
from codecs import BOM_UTF8
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Literal

Profile = Literal["OD-01", "OD-02"]
Scope = Literal["SYNTHETIC", "TWSE_REPORTED"]
LIMIT = 8 * 1024 * 1024
MAX_ROWS = 2000
FIELD_LIMIT = 4096
PARSER_VERSION = "twse-csv-v1"
TOKEN = re.compile(r'(?:"(?:[^"]|"")*"|[^",\r\n]*)(,|\r?\n|\Z)')

ISSUER_HEADERS = (
    "出表日期",
    "公司代號",
    "公司名稱",
    "公司簡稱",
    "外國企業註冊地國",
    "產業別",
    "住址",
    "營利事業統一編號",
    "董事長",
    "總經理",
    "發言人",
    "發言人職稱",
    "代理發言人",
    "總機電話",
    "成立日期",
    "上市日期",
    "普通股每股面額",
    "實收資本額",
    "私募股數",
    "特別股",
    "編制財務報表類型",
    "股票過戶機構",
    "過戶電話",
    "過戶地址",
    "簽證會計師事務所",
    "簽證會計師1",
    "簽證會計師2",
    "英文簡稱",
    "英文通訊地址",
    "傳真機號碼",
    "電子郵件信箱",
    "網址",
    "已發行普通股數或TDR原股發行股數",
)
REVENUE_HEADERS = (
    "出表日期",
    "資料年月",
    "公司代號",
    "公司名稱",
    "產業別",
    "營業收入-當月營收",
    "營業收入-上月營收",
    "營業收入-去年當月營收",
    "營業收入-上月比較增減(%)",
    "營業收入-去年同月增減(%)",
    "累計營業收入-當月累計營收",
    "累計營業收入-去年累計營收",
    "累計營業收入-前期比較增減(%)",
    "備註",
)
HEADERS: dict[Profile, tuple[str, ...]] = {"OD-01": ISSUER_HEADERS, "OD-02": REVENUE_HEADERS}


class SnapshotError(ValueError):
    """A structural or field error. The message does not contain source text."""


def require(condition: object, reason: str) -> None:
    if not condition:
        raise SnapshotError(reason)


@dataclass(frozen=True)
class ReportedRow:
    issuer_code: str
    ordinal: int
    first_line: int
    last_line: int
    fields: tuple[str, ...]
    report_date: date
    period_start: date | None
    period_end: date | None
    amount: int | None
    incorporated: date | None
    listed: date | None
    attributes: tuple[tuple[str, str | None], ...]

    def version_identity(self, profile: Profile, scope: Scope) -> str:
        """Hash only projected reported content, excluding its delivery context."""
        body = (
            profile,
            scope,
            self.issuer_code,
            self.period_start,
            self.period_end,
            self.amount,
            self.incorporated,
            self.listed,
            self.attributes,
        )
        return sha256(
            b"pitlab-reported-version-v1\0"
            + json.dumps(body, default=date.isoformat, separators=(",", ":")).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    profile: Profile
    raw: bytes
    rows: tuple[ReportedRow, ...]

    @property
    def digest(self) -> str:
        return sha256(self.raw).hexdigest()


def _records(profile: Profile, raw: bytes) -> list[tuple[int, int, tuple[str, ...]]]:
    require(0 < len(raw) <= LIMIT and raw.startswith(BOM_UTF8), "CSV_SIZE_OR_BOM")
    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeError:
        raise SnapshotError("CSV_ENCODING") from None
    require("\x00" not in text, "CSV_ENCODING")
    start = 0
    while start < len(text):
        match = TOKEN.match(text, start)
        require(match is not None, "CSV_QUOTING")
        assert match is not None
        require(match.start(1) - start <= 2 * FIELD_LIMIT + 2, "CSV_FIELD_LIMIT")
        start = match.end()
    try:
        source = csv.reader(io.StringIO(text, newline=""), strict=True)
        require(next(source, None) == list(HEADERS[profile]), "CSV_HEADER")
        rows: list[tuple[int, int, tuple[str, ...]]] = []
        previous_line = source.line_num
        for row in source:
            require(len(row) == len(HEADERS[profile]), "CSV_WIDTH")
            require(all(len(field) <= FIELD_LIMIT for field in row), "CSV_FIELD_LIMIT")
            require(len(rows) < MAX_ROWS, "CSV_ROW_LIMIT")
            rows.append((previous_line + 1, source.line_num, tuple(row)))
            previous_line = source.line_num
        require(bool(rows), "CSV_EMPTY_SNAPSHOT")
        return rows
    except csv.Error:
        raise SnapshotError("CSV_QUOTING") from None


def digits(value: str, pattern: str, reason: str) -> str:
    require(re.fullmatch(pattern, value), reason)
    return value


def date_field(value: str, *, roc: bool, month: bool = False) -> date:
    reason = (
        "INVALID_ECONOMIC_MONTH"
        if month
        else "INVALID_REPORT_DATE"
        if roc
        else "INVALID_GREGORIAN_DATE"
    )
    width = 3 if roc else 4
    digits(value, rf"[0-9]{{{width + (2 if month else 4)}}}", reason)
    year = int(value[:width])
    require(year > 0, reason)
    try:
        return date(
            year + (1911 if roc else 0),
            int(value[width : width + 2]),
            1 if month else int(value[-2:]),
        )
    except ValueError:
        raise SnapshotError(reason) from None


def label(value: str, *, limit: int = 256) -> str:
    require(
        0 < len(value) <= limit
        and bool(value.strip())
        and all(not unicodedata.category(char).startswith("C") for char in value),
        "INVALID_SOURCE_LABEL",
    )
    return value


def _project(
    profile: Profile, ordinal: int, first: int, last: int, fields: tuple[str, ...]
) -> ReportedRow:
    report = date_field(fields[0], roc=True)
    period = end = incorporated = listed = None
    amount = None
    attributes: dict[str, str | None] = {}
    code = digits(
        fields[1 if profile == "OD-01" else 2], r"[0-9]{4}(?:[0-9]{2})?", "INVALID_COMPANY_CODE"
    )
    if profile == "OD-01":
        country = fields[4].rstrip(" \u3000\t")
        incorporated = date_field(fields[14], roc=False)
        listed = date_field(fields[15], roc=False)
        attributes = {
            "name": label(fields[2]),
            "short_name": label(fields[3]),
            "foreign_registration": None if country == "－" else label(country),
            "foreign_registration_state": "PLACEHOLDER" if country == "－" else "REPORTED",
            "industry_code": digits(fields[5], r"[0-9]{2}", "INVALID_INDUSTRY_CODE"),
            "registration": digits(fields[7], r"[0-9]{8}", "INVALID_REGISTRATION"),
            "statement_type": digits(fields[20], r"[12]", "INVALID_STATEMENT_TYPE"),
        }
    else:
        period = date_field(fields[1], roc=True, month=True)
        end = date(period.year + (period.month == 12), period.month % 12 + 1, 1)
        if fields[5] != "":
            amount = int(digits(fields[5], r"[+-]?[0-9]{1,30}", "INVALID_REPORTED_AMOUNT"))
        label(fields[3])
        label(fields[4])
    return ReportedRow(
        code,
        ordinal,
        first,
        last,
        fields,
        report,
        period,
        end,
        amount,
        incorporated,
        listed,
        tuple(attributes.items()),
    )


def parse_snapshot(profile: Profile, raw: bytes) -> Snapshot:
    """Parse an entire bounded snapshot or refuse it with a safe row ordinal."""
    require(isinstance(profile, str) and profile in HEADERS, "UNKNOWN_TWSE_PROFILE")
    require(type(raw) is bytes, "CSV_BYTES_REQUIRED")
    rows = []
    seen = set()
    for ordinal, (first, last, fields) in enumerate(_records(profile, raw), 1):
        try:
            row = _project(profile, ordinal, first, last, fields)
            key = row.issuer_code, row.period_start
            require(key not in seen, "DUPLICATE_LOGICAL_KEY")
        except SnapshotError as error:
            raise SnapshotError(f"ROW_{ordinal}:{error}") from None
        seen.add(key)
        rows.append(row)
    return Snapshot(profile, raw, tuple(rows))
