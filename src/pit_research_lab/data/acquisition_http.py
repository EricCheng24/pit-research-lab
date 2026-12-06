"""One allowlisted HTTPS GET with an independently enforced transport deadline."""

import json
import re
import ssl
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from typing import BinaryIO, Literal, cast
from urllib.parse import urlsplit

from .acquisition_sources import CONNECT_SECONDS, READ_SECONDS, SOURCES, TOTAL_SECONDS
from .twse import LIMIT

RequestState = Literal["NOT_SENT", "SENT", "UNKNOWN"]
CSV_TYPES = {
    "text/csv",
    "application/csv",
    "application/octet-stream",
    "application/vnd.ms-excel",
    "text/plain",
}
_CHUNK_LINE_LIMIT = 4096
_TRAILERS_LIMIT = 16384
_TOKEN = rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_QUOTED = rb'"(?:[\t\x20\x21\x23-\x5b\x5d-\x7e\x80-\xff]|\\[\t\x20-\x7e\x80-\xff])*"'
_CHUNK_SIZE = re.compile(
    rb"([0-9a-fA-F]+)(?:[ \t]*;[ \t]*"
    + _TOKEN
    + rb"(?:[ \t]*=[ \t]*(?:"
    + _TOKEN
    + rb"|"
    + _QUOTED
    + rb"))?)*"
)
_TRAILER = re.compile(rb"(" + _TOKEN + rb"):[\t\x20-\x7e\x80-\xff]*")
_FORBIDDEN_TRAILERS = {
    b"content-length",
    b"transfer-encoding",
    b"content-encoding",
    b"content-type",
}


@dataclass(frozen=True)
class Response:
    raw: bytes
    status: int
    headers: dict[str, str]
    completed_at: str


class TransportError(Exception):
    def __init__(
        self,
        reason: str,
        request_state: RequestState,
        status: int | None = None,
        headers: dict[str, str] | None = None,
        completed_at: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.request_state = request_state
        self.status = status
        self.headers = headers or {}
        self.completed_at = completed_at


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _http_date(value: str) -> str | None:
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC).isoformat()
    except (ValueError, OverflowError, TypeError):
        pass
    return None


def _safe_headers(response: HTTPResponse) -> dict[str, str]:
    if response.headers.defects:
        raise TransportError("INVALID_HTTP_HEADERS", "SENT", response.status)
    result = {}
    for name in (
        "Content-Type",
        "Content-Length",
        "Content-Encoding",
        "Transfer-Encoding",
        "Date",
        "Last-Modified",
        "ETag",
        "Retry-After",
    ):
        values = response.headers.get_all(name, [])
        if len(values) > 1:
            raise TransportError("AMBIGUOUS_HTTP_HEADERS", "SENT", response.status)
        if not values:
            continue
        value = values[0].strip()
        if len(value) > 256 or not value.isascii() or not value.isprintable():
            if name in ("Content-Type", "Content-Length", "Content-Encoding", "Transfer-Encoding"):
                raise TransportError("INVALID_HTTP_HEADERS", "SENT", response.status)
            continue
        if name in ("Date", "Last-Modified") or (
            name == "Retry-After" and not re.fullmatch(r"[0-9]{1,12}", value)
        ):
            normalized = _http_date(value)
            if normalized is None:
                continue
            value = normalized
        if name == "ETag" and not re.fullmatch(r'(?:W/)?"[\x21\x23-\x7e]{0,128}"', value):
            continue
        if name == "Content-Type":
            value = value.split(";", 1)[0].strip().lower()
            if not re.fullmatch(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", value):
                raise TransportError("INVALID_HTTP_HEADERS", "SENT", response.status)
        if name in {"Content-Encoding", "Transfer-Encoding"}:
            value = value.lower()
        result[name] = value
    return result


class _ChunkError(ValueError):
    """An incomplete or invalid wire frame, independent of the CSV body."""


def _chunk_line(stream: BinaryIO) -> bytes:
    line = stream.readline(_CHUNK_LINE_LIMIT + 1)
    if len(line) > _CHUNK_LINE_LIMIT:
        raise _ChunkError("CHUNK_METADATA_LIMIT")
    if not line.endswith(b"\r\n"):
        raise _ChunkError(
            "INVALID_CHUNK_FRAMING" if line.endswith(b"\n") else "INCOMPLETE_RESPONSE"
        )
    return line[:-2]


def _read_chunked(stream: BinaryIO) -> bytearray:
    """Consume the still-framed body from HTTPResponse's buffered socket stream."""
    body = bytearray()
    while True:
        match = _CHUNK_SIZE.fullmatch(_chunk_line(stream))
        if match is None:
            raise _ChunkError("INVALID_CHUNK_FRAMING")
        size = int(match[1], 16)
        if size == 0:
            break
        if size > LIMIT - len(body):
            raise _ChunkError("PAYLOAD_TOO_LARGE")
        remaining = size
        while remaining:
            data = stream.read(min(65536, remaining))
            if not data:
                raise _ChunkError("INCOMPLETE_RESPONSE")
            body.extend(data)
            remaining -= len(data)
        delimiter = stream.read(2)
        if len(delimiter) != 2:
            raise _ChunkError("INCOMPLETE_RESPONSE")
        if delimiter != b"\r\n":
            raise _ChunkError("INVALID_CHUNK_FRAMING")

    total = 0
    while True:
        line = _chunk_line(stream)
        total += len(line) + 2
        if total > _TRAILERS_LIMIT:
            raise _ChunkError("CHUNK_METADATA_LIMIT")
        if not line:
            return body
        trailer = _TRAILER.fullmatch(line)
        if trailer is None or trailer[1].lower() in _FORBIDDEN_TRAILERS:
            raise _ChunkError("INVALID_CHUNK_FRAMING")


def _read(response: HTTPResponse) -> Response:
    status = response.status
    headers = _safe_headers(response)

    def reject(reason: str, completion: str | None = None) -> TransportError:
        return TransportError(reason, "SENT", status, headers, completion)

    if status in (401, 403, 451):
        raise reject("ACCESS_REFUSED")
    if status == 429:
        raise reject("RATE_LIMITED")
    if 300 <= status < 400:
        raise reject("REDIRECT_WITHHELD")
    if status != 200:
        raise reject("UNEXPECTED_HTTP_STATUS")

    length = headers.get("Content-Length")
    framing = headers.get("Transfer-Encoding")
    if (framing is not None and framing != "chunked") or (
        framing == "chunked" and length is not None
    ):
        raise reject("INVALID_RESPONSE_FRAMING")
    if length is None and framing is None:
        raise reject("UNKNOWN_RESPONSE_LENGTH")
    if length is not None and not re.fullmatch(r"[0-9]{1,15}", length):
        raise reject("INVALID_CONTENT_LENGTH")
    expected = int(length) if length is not None else None
    if expected is not None and expected > LIMIT:
        raise reject("PAYLOAD_TOO_LARGE")
    if headers.get("Content-Encoding", "identity") != "identity":
        raise reject("CONTENT_ENCODING_WITHHELD")
    if headers.get("Content-Type") not in CSV_TYPES:
        raise reject("UNEXPECTED_MEDIA_TYPE")

    body = bytearray()
    try:
        if framing == "chunked":
            stream = response.fp
            if stream is None:
                raise reject("INCOMPLETE_RESPONSE")
            # HTTPResponse has consumed the headers but its dechunker is deliberately bypassed.
            body = _read_chunked(stream)
        else:
            while chunk := response.read1(min(65536, LIMIT + 1 - len(body))):
                body.extend(chunk)
                if len(body) > LIMIT:
                    raise reject("PAYLOAD_TOO_LARGE")
    except _ChunkError as error:
        raise reject(str(error)) from None
    except TimeoutError:
        raise reject("RESPONSE_TIMEOUT") from None
    except (HTTPException, OSError, ValueError):
        raise reject("INCOMPLETE_RESPONSE") from None
    if expected is not None and len(body) != expected:
        raise reject("INCOMPLETE_RESPONSE")
    completed = now()
    probe = body[:8192].decode("utf-8-sig", errors="replace").lstrip()
    if probe.startswith(("<", "{", "[")) or re.match(
        r"(?:\"\s*)?(?:access denied|request rejected|forbidden|captcha|too many requests"
        r"|安全性錯誤|拒絕存取|查詢過於頻繁|系統發生錯誤)",
        probe,
        re.IGNORECASE,
    ):
        raise reject("ERROR_DOCUMENT", completed)
    if not body:
        raise reject("EMPTY_HTTP_BODY", completed)
    return Response(bytes(body), status, headers, completed)


def _request(source_name: str) -> Response:
    source = SOURCES.get(source_name)
    if source is None or not source.live:
        raise TransportError("SOURCE_LIVE_WITHHELD", "NOT_SENT")
    locator = urlsplit(source.url)
    assert locator.scheme == "https" and locator.hostname is not None
    assert locator.username is None and locator.password is None and locator.fragment == ""
    connection = HTTPSConnection(
        locator.hostname, timeout=CONNECT_SECONDS, context=ssl.create_default_context()
    )
    target = locator.path + (f"?{locator.query}" if locator.query else "")
    try:
        try:
            connection.connect()
        except ssl.SSLError:
            raise TransportError("TLS_FAILED", "NOT_SENT") from None
        except TimeoutError:
            raise TransportError("CONNECTION_TIMEOUT", "NOT_SENT") from None
        except OSError:
            raise TransportError("CONNECTION_FAILED", "NOT_SENT") from None
        assert connection.sock is not None
        connection.sock.settimeout(READ_SECONDS)
        try:
            connection.request(
                "GET",
                target,
                headers={
                    "Accept": "text/csv",
                    "Accept-Encoding": "identity",
                    "User-Agent": "PIT Research Lab operator acquisition",
                    "Connection": "close",
                },
            )
        except (OSError, HTTPException):
            raise TransportError("REQUEST_SEND_FAILED", "UNKNOWN") from None
        try:
            reply = connection.getresponse()
        except TimeoutError:
            raise TransportError("RESPONSE_TIMEOUT", "SENT") from None
        except (OSError, HTTPException, ValueError):
            raise TransportError("INVALID_HTTP_RESPONSE", "SENT") from None
        with reply:
            return _read(reply)
    finally:
        connection.close()


def _worker(source_name: str) -> None:
    try:
        response = _request(source_name)
    except TransportError as error:
        envelope = {
            "reason": str(error),
            "request_state": error.request_state,
            "status": error.status,
            "headers": error.headers,
            "completed_at": error.completed_at,
        }
        sys.stdout.buffer.write(json.dumps(envelope).encode() + b"\n")
        return
    envelope = {
        "status": response.status,
        "headers": response.headers,
        "completed_at": response.completed_at,
    }
    sys.stdout.buffer.write(json.dumps(envelope).encode() + b"\n" + response.raw)


def fetch(source_name: str) -> Response:
    """Bound even blocking DNS and TLS platform calls with one child deadline."""
    source = SOURCES.get(source_name)
    if source is None or not source.live:
        raise TransportError("SOURCE_LIVE_WITHHELD", "NOT_SENT")
    command = [
        sys.executable,
        "-c",
        "from pit_research_lab.data.acquisition_http import _worker; import sys; _worker(sys.argv[1])",
        source.name,
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TOTAL_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TransportError("TOTAL_TIMEOUT", "UNKNOWN") from None
    except OSError:
        raise TransportError("TRANSPORT_START_FAILED", "NOT_SENT") from None
    line, sep, raw = result.stdout.partition(b"\n")
    if result.returncode or not sep or len(line) > 4096 or len(raw) > LIMIT:
        raise TransportError("TRANSPORT_WORKER_FAILED", "UNKNOWN")
    message = cast(dict[str, object], json.loads(line))
    status = cast(int | None, message["status"])
    headers = cast(dict[str, str], message["headers"])
    completed = cast(str | None, message["completed_at"])
    if "reason" in message:
        raise TransportError(
            str(message["reason"]),
            cast(RequestState, message["request_state"]),
            status,
            headers,
            completed,
        )
    assert status == 200 and completed is not None
    return Response(raw, status, headers, completed)
