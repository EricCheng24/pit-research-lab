"""Native acquisition tests with synthetic files, a local HTTP peer and injected faults."""

import csv
import io
import json
import os
import ssl
import subprocess
import sys
import threading
import time
from codecs import BOM_UTF8
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID

import pytest

from pit_research_lab import cli
from pit_research_lab.data import acquisition as custody
from pit_research_lab.data import acquisition_http as http
from pit_research_lab.data import acquisition_sources as profiles
from pit_research_lab.data import disclosure, twse

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/twse"
DL = "終止上市日期,公司名稱,上市編號\r\n1090131,Synthetic,0027\r\n".encode()
OD = (FIXTURES / "od02-revenue.csv").read_bytes()
OBSERVED = "2026-12-06T08:00:01+00:00"


def csv_body(headers, *rows):
    output = io.StringIO(newline="")
    csv.writer(output).writerows([headers, *rows])
    return BOM_UTF8 + output.getvalue().encode()


def revenue():
    return [
        "1090210",
        "10901",
        "0027",
        "Synthetic issuer",
        "Synthetic sector",
        "1024",
        "",
        "",
        "0.25",
        "",
        "",
        "",
        "",
        "",
    ]


def response(raw):
    return http.Response(raw, 200, {"Content-Type": "text/csv"}, OBSERVED)


def run_cli(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["pitlab", *args])
    try:
        cli.main()
        code = 0
    except SystemExit as error:
        code = error.code
    out = capsys.readouterr()
    return code, json.loads(out.out) if out.out else None


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    folder = tmp_path / "workspace"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(custody, "_workspace", lambda: folder)
    return folder


def directory(workspace, record):
    return workspace / "acquisition" / "test" / record["attempt_id"]


def test_t01_four_exact_profiles():
    assert {k: (v.dataset, v.url) for k, v in profiles.SOURCES.items()} == {
        "OD-01": ("18419", "https://mopsfin.twse.com.tw/opendata/t187ap03_L.csv"),
        "OD-02": ("18420", "https://mopsfin.twse.com.tw/opendata/t187ap05_L.csv"),
        "A11": ("18415", "https://mopsfin.twse.com.tw/opendata/t187ap04_L.csv"),
        "DL-01": (
            "11543",
            "https://www.twse.com.tw/company/suspendListingCsvAndHtml?type=open_data",
        ),
    }
    assert all(
        not custody.profile_info(source)["scheduled_eligibility"]
        for source in profiles.SOURCES.values()
    )


@pytest.mark.parametrize("source", ["TV01", "SEC", "https://unapproved.test/file.csv"])
def test_t02_t05_unknown_historical_or_arbitrary_locator_rejected(monkeypatch, capsys, source):
    monkeypatch.setattr(http.subprocess, "run", lambda *_a, **_kw: pytest.fail("child reached"))
    assert run_cli(monkeypatch, capsys, "acquire", "fetch", "--source", source, "--live")[0] == 2
    with pytest.raises(http.TransportError, match="SOURCE_LIVE_WITHHELD"):
        http.fetch(source)


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_t03_default_and_dry_run(monkeypatch, capsys, workspace, flags):
    monkeypatch.setattr(http, "fetch", lambda *_: pytest.fail("network reached"))
    code, out = run_cli(monkeypatch, capsys, "acquire", "fetch", "--source", "OD-02", *flags)
    assert code == 0 and out["request_state"] == "NOT_SENT"
    assert list(workspace.iterdir()) == []


def test_t04_disabled_profile_uses_no_transport(monkeypatch, capsys, workspace):
    disabled = replace(profiles.SOURCES["OD-02"], live=False)
    monkeypatch.setattr(custody, "SOURCES", {"OD-02": disabled})
    monkeypatch.setattr(http, "SOURCES", {"OD-02": disabled})
    monkeypatch.setattr("pit_research_lab.data.acquisition_cli.SOURCES", {"OD-02": disabled})
    monkeypatch.setattr(http.subprocess, "run", lambda *_a, **_kw: pytest.fail("child reached"))
    code, value = run_cli(monkeypatch, capsys, "acquire", "fetch", "--source", "OD-02", "--live")
    assert code == 2 and value["state"] == "WITHHELD"
    assert value["observation_id"] is None and list(workspace.iterdir()) == []
    with pytest.raises(http.TransportError, match="SOURCE_LIVE_WITHHELD"):
        http.fetch("OD-02")


@pytest.fixture
def local_peer(monkeypatch):
    requests = []

    class Peer(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append(self.path)
            wire, delay, tail = self.server.answer
            if delay:
                time.sleep(delay)
            try:
                self.connection.sendall(wire)
                if tail is not None:
                    time.sleep(2)
                    self.connection.sendall(tail)
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        monkeypatch.setattr(
            http,
            "HTTPSConnection",
            lambda _host, **kw: HTTPConnection(*server.server_address, timeout=kw["timeout"]),
        )

        def arrange(wire, delay=0, *, worker=False, tail=None):
            server.answer = (wire, delay, tail)
            if worker:
                real_run = subprocess.run
                host, port = server.server_address
                # Keep the real supervisor and worker envelope. Swap its socket at the test peer.
                worker_code = (
                    "import sys; from http.client import HTTPConnection; "
                    "from pit_research_lab.data import acquisition_http as http; "
                    "http.HTTPSConnection = lambda _host, **kw: "
                    "HTTPConnection(sys.argv[2], int(sys.argv[3]), timeout=kw['timeout']); "
                    "http._worker(sys.argv[1])"
                )

                def run_worker(command, **kwargs):
                    return real_run(
                        [command[0], "-c", worker_code, command[-1], host, str(port)], **kwargs
                    )

                monkeypatch.setattr(http.subprocess, "run", run_worker)
            return requests

        try:
            yield arrange
        finally:
            server.shutdown()
            thread.join(timeout=2)


def wire(body, header=None, status=200):
    defaults = b"Content-Type: text/csv\r\n" + f"Content-Length: {len(body)}\r\n".encode()
    return (
        f"HTTP/1.1 {status} Test\r\n".encode()
        + (defaults if header is None else header)
        + b"\r\n"
        + body
    )


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (wire(b"", b"Location: https://elsewhere.test/\r\n", 302), "REDIRECT_WITHHELD"),
        (wire(b"", status=401), "ACCESS_REFUSED"),
        (wire(b"", status=403), "ACCESS_REFUSED"),
        (wire(b"", b"Retry-After: 42\r\n", 429), "RATE_LIMITED"),
        (wire(b"<html>CAPTCHA</html>"), "ERROR_DOCUMENT"),
        (wire(b"Access denied"), "ERROR_DOCUMENT"),
        (
            wire(b"<html/>", b"Content-Type: text/html\r\nContent-Length: 7\r\n"),
            "UNEXPECTED_MEDIA_TYPE",
        ),
        (wire(b"", b"Content-Type: text/csv\r\nContent-Length: 8388609\r\n"), "PAYLOAD_TOO_LARGE"),
        (wire(b"123", b"Content-Type: text/csv\r\nContent-Length: 4\r\n"), "INCOMPLETE_RESPONSE"),
        (
            wire(b"1\r\na\r\n", b"Content-Type: text/csv\r\nTransfer-Encoding: chunked\r\n"),
            "INCOMPLETE_RESPONSE",
        ),
        (wire(b"x", b"Content-Type: text/csv\r\n"), "UNKNOWN_RESPONSE_LENGTH"),
        (
            wire(
                b"x", b"Content-Type: text/csv\r\nContent-Length: 1\r\nContent-Encoding: gzip\r\n"
            ),
            "CONTENT_ENCODING_WITHHELD",
        ),
        (
            wire(
                b"x",
                b"Content-Type: text/csv\r\nContent-Length: 1\r\nTransfer-Encoding: chunked\r\n",
            ),
            "INVALID_RESPONSE_FRAMING",
        ),
        (wire(b"", b"Content-Type: text/csv\r\nContent-Length: 0\r\n"), "EMPTY_HTTP_BODY"),
    ],
)
def test_t05_t06_t08_local_http_failure(local_peer, message, reason):
    requests = local_peer(message)
    with pytest.raises(http.TransportError, match=reason) as error:
        http._request("OD-02")
    assert error.value.request_state == "SENT"
    assert requests == ["/opendata/t187ap05_L.csv"]
    assert "Location" not in error.value.headers


def test_t08_chunked_success_and_filtered_headers(local_peer):
    local_peer(
        wire(
            b"3\r\nabc\r\n0\r\n\r\n",
            b"Content-Type: text/csv\r\nTransfer-Encoding: chunked\r\nSet-Cookie: synthetic\r\n",
        )
    )
    result = http._request("DL-01")
    assert result.raw == b"abc" and "Set-Cookie" not in result.headers
    assert result.headers["Transfer-Encoding"] == "chunked"


def chunked_wire(framed):
    return wire(framed, b"Content-Type: text/csv\r\nTransfer-Encoding: chunked\r\n")


@pytest.mark.parametrize(
    ("framed", "body"),
    [
        (b"3\r\nabc\r\n0\r\n\r\n", b"abc"),
        (b"2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n", b"abcde"),
        (
            b'3 ; name = "a\\"b"\r\nabc\r\n0;end\r\nX-Note: value\r\nX-Empty:\r\n\r\n',
            b"abc",
        ),
    ],
    ids=["MR01", "MR02", "MR03"],
)
def test_chunked_supported_framing(local_peer, framed, body):
    requests = local_peer(chunked_wire(framed))
    result = http._request("OD-02")
    assert result.raw == body and result.completed_at
    assert result.headers == {"Content-Type": "text/csv", "Transfer-Encoding": "chunked"}
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("framed", "reason"),
    [
        (b"3\r\nabc\r\n0\r\n", "INCOMPLETE_RESPONSE"),
        (b"3\r\nabcXX0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b"3\r\nabc\r\n0\r\nX-Note: value\r\n", "INCOMPLETE_RESPONSE"),
        (b"3\r\nabc\r\n0\r\nX-Note: value\r\n\r", "INCOMPLETE_RESPONSE"),
        (b"3\r\nabc\r\n", "INCOMPLETE_RESPONSE"),
        (b"3\r\nab", "INCOMPLETE_RESPONSE"),
        (b"+3\r\nabc\r\n0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b"0x3\r\nabc\r\n0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b"3\nabc\r\n0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b"3;=x\r\nabc\r\n0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b'3;x="\x7f"\r\nabc\r\n0\r\n\r\n', "INVALID_CHUNK_FRAMING"),
        (b"3\r\nabc\r\n0\r\nX-Note : x\r\n\r\n", "INVALID_CHUNK_FRAMING"),
    ],
    ids=[
        "MR04",
        "MR05",
        "MR06",
        "MR06-partial-crlf",
        "MR07",
        "MR08",
        "MR09-sign",
        "MR09-prefix",
        "MR09-line",
        "MR09-extension",
        "MR09-extension-ctl",
        "MR06-trailer-name",
    ],
)
def test_chunked_rejects_malformed_framing(local_peer, framed, reason):
    requests = local_peer(chunked_wire(framed))
    with pytest.raises(http.TransportError, match=f"^{reason}$") as error:
        http._request("OD-02")
    assert error.value.status == 200 and error.value.completed_at is None
    assert len(requests) == 1


def test_mr10_chunked_cumulative_payload_limit(local_peer, monkeypatch):
    monkeypatch.setattr(http, "LIMIT", 5)
    local_peer(chunked_wire(b"3\r\nabc\r\n3\r\ndef\r\n0\r\n\r\n"))
    with pytest.raises(http.TransportError, match="PAYLOAD_TOO_LARGE"):
        http._request("OD-02")
    local_peer(chunked_wire(b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"))
    assert http._request("OD-02").raw == b"abcde"


@pytest.mark.parametrize(
    ("encoded", "reason"),
    [
        (wire(b"", b"X-Large: " + b"A" * 65536 + b"\r\n"), "INVALID_HTTP_RESPONSE"),
        (chunked_wire(b"1;x=" + b"a" * 4096 + b"\r\na\r\n0\r\n\r\n"), "CHUNK_METADATA_LIMIT"),
        (
            chunked_wire(b"1\r\na\r\n0\r\nX-Large: " + b"a" * 4096 + b"\r\n\r\n"),
            "CHUNK_METADATA_LIMIT",
        ),
        (
            chunked_wire(b"1\r\na\r\n0\r\n" + (b"X: " + b"a" * 4000 + b"\r\n") * 5 + b"\r\n"),
            "CHUNK_METADATA_LIMIT",
        ),
    ],
    ids=["response-header", "size-extension", "single-trailer", "cumulative-trailers"],
)
def test_mr11_metadata_limits(local_peer, encoded, reason):
    local_peer(encoded)
    with pytest.raises(http.TransportError, match=f"^{reason}$"):
        http._request("OD-02")


def test_mr11_worker_total_deadline_during_trailers(local_peer, monkeypatch):
    requests = local_peer(chunked_wire(b"1\r\na\r\n0\r\n"), worker=True, tail=b"\r\n")
    monkeypatch.setattr(http, "TOTAL_SECONDS", 1)
    with pytest.raises(http.TransportError, match="TOTAL_TIMEOUT"):
        http.fetch("OD-02")
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("encoded", "reason"),
    [
        (
            wire(b"", b"Transfer-Encoding: chunked\r\nContent-Length: 3\r\n"),
            "INVALID_RESPONSE_FRAMING",
        ),
        (
            wire(b"", b"Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n"),
            "AMBIGUOUS_HTTP_HEADERS",
        ),
        (wire(b"", b"Content-Length: 0\r\nContent-Length: 0\r\n"), "AMBIGUOUS_HTTP_HEADERS"),
        (wire(b"", b"Transfer-Encoding: gzip, chunked\r\n"), "INVALID_RESPONSE_FRAMING"),
        (
            wire(b"abc", b"Content-Length: 3\r\nTransfer-Encoding : chunked\r\n"),
            "INVALID_HTTP_HEADERS",
        ),
        (chunked_wire(b"3\r\nabc\r\n0\r\nContent-Length: 3\r\n\r\n"), "INVALID_CHUNK_FRAMING"),
        (
            chunked_wire(b"3\r\nabc\r\n0\r\nTransfer-Encoding: chunked\r\n\r\n"),
            "INVALID_CHUNK_FRAMING",
        ),
    ],
    ids=[
        "te-cl",
        "duplicate-te",
        "duplicate-cl",
        "coding-list",
        "malformed-field",
        "trailer-cl",
        "trailer-te",
    ],
)
def test_mr12_refuses_ambiguous_framing(local_peer, encoded, reason):
    local_peer(encoded)
    with pytest.raises(http.TransportError, match=f"^{reason}$"):
        http._request("OD-02")


def test_mr13_content_length_preserves_exact_body(local_peer):
    local_peer(wire(OD))
    assert http._request("OD-02").raw == OD
    local_peer(
        wire(OD[:-1], b"Content-Type: text/csv\r\n" + f"Content-Length: {len(OD)}\r\n".encode())
    )
    with pytest.raises(http.TransportError, match="INCOMPLETE_RESPONSE"):
        http._request("OD-02")


@pytest.mark.parametrize(
    ("tail", "reason"),
    [
        (b"\r\n0\r\n", "INCOMPLETE_RESPONSE"),
        (b"XX0\r\n\r\n", "INVALID_CHUNK_FRAMING"),
        (b"\r\n0\r\nX-Trace: example\r\n\r", "INCOMPLETE_RESPONSE"),
    ],
    ids=["missing-terminator", "bad-data-crlf", "incomplete-trailer"],
)
def test_mr14_parseable_body_cannot_create_observation(
    local_peer, workspace, monkeypatch, capsys, tail, reason
):
    assert len(twse.parse_snapshot("OD-02", OD).rows) == 3
    requests = local_peer(chunked_wire(f"{len(OD):x}\r\n".encode() + OD + tail), worker=True)
    code, failure = run_cli(
        monkeypatch, capsys, "acquire", "fetch", "--source", "OD-02", "--store", "test", "--live"
    )
    assert code == 2 and failure["state"] == "ACQUISITION_FAILED"
    assert failure["reason"] == reason and failure["http_status"] == 200
    assert failure["observation_id"] is None and failure["response_completed_at"] is None
    assert not any(
        failure[key] for key in ("complete_payload_received", "raw_preserved", "import_eligible")
    )
    folder = directory(workspace, failure)
    assert sorted(path.name for path in folder.iterdir()) == ["attempt.json", "outcome.json"]
    assert json.loads((folder / "outcome.json").read_bytes()) == failure
    with pytest.raises(custody.AcquisitionError, match="NO_COMPLETED_CAPTURE"):
        custody.saved("test", UUID(failure["attempt_id"]), revalidate=True)
    assert len(requests) == 1


def test_mr15_complete_chunked_lifecycle_capture(local_peer, workspace, monkeypatch, capsys):
    chunks = [DL[:4], DL[4:]]
    encoded = b"".join(f"{len(part):x}\r\n".encode() + part + b"\r\n" for part in chunks)
    requests = local_peer(chunked_wire(encoded + b"0\r\n\r\n"), worker=True)
    code, result = run_cli(
        monkeypatch, capsys, "acquire", "fetch", "--source", "DL-01", "--store", "test", "--live"
    )
    assert code == 0 and result["state"] == "VALIDATED"
    assert result["record_count"] == 1 and result["observation_id"]
    assert (directory(workspace, result) / "capture/source.csv").read_bytes() == DL
    assert result["sha256"] == sha256(DL).hexdigest() and not result["import_eligible"]
    assert len(requests) == 1


def test_t07_tls_default_certificate_check_and_connect_timeout(monkeypatch):
    class Connection:
        def __init__(self, _host, *, timeout, context):
            assert timeout == http.CONNECT_SECONDS
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED

        def connect(self):
            raise self.problem

        def close(self):
            pass

    monkeypatch.setattr(http, "HTTPSConnection", Connection)
    for problem, reason in (
        (ssl.SSLCertVerificationError("synthetic untrusted server"), "TLS_FAILED"),
        (TimeoutError(), "CONNECTION_TIMEOUT"),
    ):
        Connection.problem = problem
        with pytest.raises(http.TransportError, match=reason) as error:
            http._request("OD-02")
        assert error.value.request_state == "NOT_SENT"


def test_t07_read_timeout(local_peer, monkeypatch):
    requests = local_peer(wire(b"x"), delay=0.12)
    monkeypatch.setattr(http, "READ_SECONDS", 0.03)
    with pytest.raises(http.TransportError, match="RESPONSE_TIMEOUT"):
        http._request("OD-02")
    assert len(requests) == 1


def test_t07_actual_worker_total_deadline(monkeypatch):
    real_run = subprocess.run

    def slow_worker(_command, **kwargs):
        return real_run([sys.executable, "-c", "import time; time.sleep(2)"], **kwargs)

    monkeypatch.setattr(http.subprocess, "run", slow_worker)
    monkeypatch.setattr(http, "TOTAL_SECONDS", 0.04)
    with pytest.raises(http.TransportError, match="TOTAL_TIMEOUT") as error:
        http.fetch("OD-02")
    assert error.value.request_state == "UNKNOWN"


def test_t09_t10_t14_t15_t16_t17_t24_capture_lifecycle(workspace, monkeypatch):
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))
    source = profiles.SOURCES["OD-02"]
    first = custody.acquire(source, "test")
    second = custody.acquire(source, "test")
    first_dir = directory(workspace, first)
    artifact = first_dir / "capture/source.csv"
    assert artifact.read_bytes() == OD and first["sha256"] == sha256(OD).hexdigest()
    assert first["sha256"] == second["sha256"]
    assert first["attempt_id"] != second["attempt_id"]
    assert first["observation_id"] != second["observation_id"]
    assert first["attempt_id"] != first["observation_id"]
    assert first["observed_at"] == OBSERVED and first["validated_at"] != OBSERVED
    for item in (first_dir, first_dir / "capture"):
        assert item.stat().st_mode & 0o777 == 0o700
    for item in (
        artifact,
        first_dir / "attempt.json",
        first_dir / "outcome.json",
        first_dir / "capture/observation.json",
    ):
        assert item.stat().st_mode & 0o777 == 0o400
    original_receipt = (first_dir / "capture/observation.json").read_bytes()
    monkeypatch.setattr(http, "fetch", lambda *_: pytest.fail("replay contacted network"))
    recheck = custody.saved("test", UUID(first["attempt_id"]), revalidate=True)
    inspection = custody.saved("test", UUID(first["attempt_id"]))
    assert recheck["observed_at"] == OBSERVED
    assert recheck["observation_id"] == first["observation_id"]
    assert (
        recheck["validation_id"] != first["validation_id"]
        and recheck["validator"] == twse.PARSER_VERSION
    )
    assert len(inspection["validations"]) == 2
    assert (first_dir / "capture/observation.json").read_bytes() == original_receipt


@pytest.mark.parametrize("path", ["world", "symlink", "escape"])
def test_t10_unsafe_destinations_do_not_request(workspace, monkeypatch, path):
    monkeypatch.setattr(http, "fetch", lambda *_: pytest.fail("network reached"))
    outer = workspace / "acquisition"
    if path == "world":
        outer.mkdir()
        outer.chmod(0o755)
        with pytest.raises(custody.AcquisitionError, match="UNSAFE_PRIVATE_PATH"):
            custody.acquire(profiles.SOURCES["OD-02"], "test")
    elif path == "symlink":
        outer.symlink_to(workspace.parent, target_is_directory=True)
        with pytest.raises(OSError):
            custody.acquire(profiles.SOURCES["OD-02"], "test")
    else:
        with pytest.raises(custody.AcquisitionError, match="INVALID_ACQUISITION_STORE"):
            custody.acquire(profiles.SOURCES["OD-02"], "../outside")


def test_t10_unsafe_saved_artifact_and_t24_integrity(workspace, monkeypatch):
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))
    record = custody.acquire(profiles.SOURCES["OD-02"], "test")
    artifact = directory(workspace, record) / "capture/source.csv"
    artifact.chmod(0o600)
    artifact.write_bytes(b"changed")
    artifact.chmod(0o400)
    with pytest.raises(custody.AcquisitionError, match="CAPTURE_INTEGRITY_MISMATCH"):
        custody.saved("test", UUID(record["attempt_id"]), revalidate=True)
    artifact.unlink()
    artifact.symlink_to(FIXTURES / "od02-revenue.csv")
    with pytest.raises(OSError):
        custody.saved("test", UUID(record["attempt_id"]), revalidate=True)


def test_t11_atomic_publish_and_required_sync(workspace, monkeypatch):
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))
    real_rename, real_fsync = os.rename, os.fsync
    stages = []

    def sync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path.name in {"source.csv", "observation.json", "staging"}:
            stages.append(path.name)
        real_fsync(fd)

    def rename(src, dst, **kwargs):
        parent = Path(os.readlink(f"/proc/self/fd/{kwargs['src_dir_fd']}"))
        assert not (parent / dst).exists()
        assert (parent / src / "source.csv").read_bytes() == OD
        assert stages[-3:] == ["source.csv", "observation.json", "staging"]
        real_rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "rename", rename)
    result = custody.acquire(profiles.SOURCES["OD-02"], "test")
    assert result["state"] == "VALIDATED"
    assert not (directory(workspace, result) / "staging").exists()


@pytest.mark.parametrize("stage", ["before-rename", "after-rename"])
def test_t12_interrupt_and_read_only_recovery(workspace, monkeypatch, stage):
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))
    real = os.rename

    def interrupted(*args, **kwargs):
        if stage == "after-rename":
            real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "rename", interrupted)
    with pytest.raises(KeyboardInterrupt):
        custody.acquire(profiles.SOURCES["OD-02"], "test")
    (folder,) = (workspace / "acquisition/test").iterdir()
    before = sorted(folder.iterdir())
    observed = custody.saved("test", UUID(folder.name))
    assert observed["state"] == "INCOMPLETE_ATTEMPT" and observed["observation_id"] is None
    assert observed["staging_present"] is (stage == "before-rename")
    assert observed["unconfirmed_capture_present"] is (stage == "after-rename")
    assert sorted(folder.iterdir()) == before
    with pytest.raises(custody.AcquisitionError, match="NO_COMPLETED_CAPTURE"):
        custody.saved("test", UUID(folder.name), revalidate=True)


def test_t13_failed_preservation_refuses_success(workspace, monkeypatch, capsys):
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))

    def fail(*_args, **_kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(os, "rename", fail)
    code, result = run_cli(
        monkeypatch, capsys, "acquire", "fetch", "--source", "OD-02", "--store", "test", "--live"
    )
    assert code == 2 and result["state"] == "PRESERVATION_FAILED"
    assert result["observation_id"] is None and not result["raw_preserved"]
    assert result["complete_payload_received"] and not result["import_eligible"]
    assert (directory(workspace, result) / "outcome.json").exists()


@pytest.mark.parametrize(
    ("source", "raw", "count", "eligible"),
    [
        ("OD-01", (FIXTURES / "od01-issuer.csv").read_bytes(), 1, True),
        ("OD-02", OD, 3, True),
        (
            "A11",
            csv_body(
                disclosure.HEADERS, ["1090210", "", "", "0027", "Synthetic", "S", "51", "", "D"]
            ),
            1,
            True,
        ),
        ("A11", csv_body(disclosure.HEADERS), 0, True),
        ("DL-01", DL, 1, False),
    ],
)
def test_t18_t19_t20_t22_t23_dispatch_and_native_boundary(
    workspace, monkeypatch, source, raw, count, eligible
):
    monkeypatch.setattr(http, "fetch", lambda _: response(raw))
    capture = custody.acquire(profiles.SOURCES[source], "test")
    assert capture["state"] == ("VALIDATED" if count else "VALID_EMPTY")
    assert capture["record_count"] == count and capture["import_eligible"] is eligible


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (csv_body(twse.REVENUE_HEADERS, revenue()[:5]), "CSV_WIDTH"),
        (csv_body(twse.REVENUE_HEADERS, revenue(), ["extra"]), "CSV_WIDTH"),
        (csv_body(twse.REVENUE_HEADERS, revenue(), revenue()), "ROW_2:DUPLICATE_LOGICAL_KEY"),
        (csv_body(twse.REVENUE_HEADERS), "CSV_EMPTY_SNAPSHOT"),
        (
            csv_body(twse.REVENUE_HEADERS, [*revenue()[:5], "bad amount", *revenue()[6:]]),
            "ROW_1:INVALID_REPORTED_AMOUNT",
        ),
    ],
)
def test_t21_t22_t25_od02_native_rejects_malformed(workspace, monkeypatch, raw, reason):
    with pytest.raises(twse.SnapshotError, match=reason):
        twse.parse_snapshot("OD-02", raw)
    monkeypatch.setattr(http, "fetch", lambda _: response(raw))
    capture = custody.acquire(profiles.SOURCES["OD-02"], "test")
    assert capture["state"] == "VALIDATION_REJECTED" and capture["reason"] == reason
    assert capture["raw_preserved"] and not capture["import_eligible"]
    assert (directory(workspace, capture) / "capture/source.csv").read_bytes() == raw
    assert not custody.saved("test", UUID(capture["attempt_id"]), revalidate=True)[
        "import_eligible"
    ]


@pytest.mark.parametrize("column", [8, 9, 12])
def test_t21_documents_unvalidated_growth_tokens_in_canonical_contract(
    workspace, monkeypatch, column
):
    row = revenue()
    row[column] = "synthetic-not-a-rate"
    raw = csv_body(twse.REVENUE_HEADERS, row)
    (parsed,) = twse.parse_snapshot("OD-02", raw).rows
    assert parsed.fields == tuple(row)
    assert parsed.amount == 1024 and parsed.attributes == ()
    monkeypatch.setattr(http, "fetch", lambda _: response(raw))
    capture = custody.acquire(profiles.SOURCES["OD-02"], "test")
    assert capture["state"] == "VALIDATED" and capture["record_count"] == 1
    assert (directory(workspace, capture) / "capture/source.csv").read_bytes() == raw
    assert row[column] not in json.dumps(capture)


def test_t23_dl_keeps_duplicates_and_conflicting_keys():
    parsed = profiles.parse_delistings(
        DL + b"1090131,Synthetic,0027\r\n1090131,Different,0027\r\n1090203,Synthetic,0027\r\n"
    )
    assert len(parsed.fields) == 4 and parsed.fields[0] == ("1090131", "Synthetic", "0027")
    assert parsed.repeated_rows == parsed.ambiguous_keys == 1
    tabbed = DL.replace(b"Synthetic", b"Synthetic\tName")
    assert profiles.parse_delistings(tabbed).fields[0][1] == "Synthetic\tName"
    for raw in (DL.replace(b"1090131", b"1090230"), DL + b"a,b", b"\xff", DL + b'a,b"c,d'):
        with pytest.raises(twse.SnapshotError):
            profiles.parse_delistings(raw)


def test_t26_t27_cli_failure_receipt_and_no_database(monkeypatch, workspace, capsys):
    monkeypatch.setattr("psycopg.connect", lambda *_a, **_kw: pytest.fail("database reached"))
    monkeypatch.setenv("PITLAB_DSN", "synthetic-forbidden-writer")

    def refused(_):
        raise http.TransportError("RATE_LIMITED", "SENT", 429, {"Retry-After": "30"})

    monkeypatch.setattr(http, "fetch", refused)
    code, error = run_cli(
        monkeypatch, capsys, "acquire", "fetch", "--source", "A11", "--store", "test", "--live"
    )
    assert code == 2 and error["state"] == "ACQUISITION_FAILED" and error["observation_id"] is None
    receipt = directory(workspace, error) / "outcome.json"
    assert json.loads(receipt.read_bytes()) == error
    assert error["response_headers"] == {"Retry-After": "30"}
    monkeypatch.setattr(http, "fetch", lambda _: response(OD))
    code, good = run_cli(
        monkeypatch, capsys, "acquire", "fetch", "--source", "OD-02", "--store", "test", "--live"
    )
    assert code == 0 and good["state"] == "VALIDATED"
    code, same = run_cli(
        monkeypatch, capsys, "acquire", "revalidate", good["attempt_id"], "--store", "test"
    )
    assert code == 0 and same["observation_id"] == good["observation_id"]
