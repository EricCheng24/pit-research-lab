"""Private file custody for one operator-triggered, bounded Native acquisition."""

import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from . import acquisition_http as http
from .acquisition_sources import (
    CONNECT_SECONDS,
    LICENSE,
    POLICY_REVISION,
    READ_SECONDS,
    SOURCES,
    TOTAL_SECONDS,
    Source,
    validate,
)
from .twse import LIMIT, SnapshotError

FORMAT = "pitlab-acquisition-v1"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
RECEIPT_LIMIT = 16384
type Record = dict[str, object]


class AcquisitionError(ValueError):
    """An operator-safe error code without source row content or credentials."""


def _require(condition: object, code: str) -> None:
    if not condition:
        raise AcquisitionError(code)


def profile_info(source: Source) -> Record:
    return {
        "receipt_format": FORMAT,
        "profile": source.name,
        "dataset": source.dataset,
        "source_locator": source.url,
        "method": "GET",
        "format": "CSV",
        "single_operator_request_eligible": source.live,
        "repeated_manual_eligibility": "subject to current catalog method and provider restrictions",
        "scheduled_eligibility": False,
        "validator": source.validator,
        "native_profile": source.native_profile,
        "max_bytes": LIMIT,
        "connect_timeout_seconds": CONNECT_SECONDS,
        "read_timeout_seconds": READ_SECONDS,
        "total_timeout_seconds": TOTAL_SECONDS,
        "redirect_limit": 0,
        "content_encoding": "identity",
        "policy_revision": POLICY_REVISION,
        "permission_ref": source.catalog,
        "rights_ref": LICENSE,
        "attribution": source.attribution,
    }


def _workspace() -> Path:
    return Path.home() / "projects" / "pitlab-workspace"


def _private(fd: int) -> None:
    mode = os.fstat(fd)
    _require(mode.st_uid == os.getuid() and mode.st_mode & 0o077 == 0, "UNSAFE_PRIVATE_PATH")


@contextmanager
def _child_dir(
    parent: int, name: str, *, create: bool = False, fresh: bool = False
) -> Iterator[int]:
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            if fresh:
                raise
        else:
            os.fsync(parent)
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        _private(fd)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _store(name: str, *, create: bool = False) -> Iterator[int]:
    _require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name), "INVALID_ACQUISITION_STORE")
    path = _workspace()
    _require(path.root == "/" and ".." not in path.parts, "UNSAFE_PRIVATE_PATH")
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        _private(fd)
        with _child_dir(fd, "acquisition", create=create) as acquisitions:
            with _child_dir(acquisitions, name, create=create) as store:
                yield store
    finally:
        os.close(fd)


def _exists(parent: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _write(parent: int, name: str, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=parent), "wb") as out:
        out.write(data)
        out.flush()
        os.fchmod(out.fileno(), 0o400)
        os.fsync(out.fileno())


def _read(parent: int, name: str, maximum: int) -> bytes:
    with os.fdopen(os.open(name, FILE_FLAGS, dir_fd=parent), "rb") as source:
        info = os.fstat(source.fileno())
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o400,
            "UNSAFE_CAPTURE_FILE",
        )
        data = source.read(maximum + 1)
    _require(len(data) <= maximum, "SAVED_FILE_LIMIT")
    return data


def _json_bytes(record: Record) -> bytes:
    return (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode()


def _json_read(parent: int, name: str) -> Record:
    value = json.loads(_read(parent, name, RECEIPT_LIMIT))
    _require(isinstance(value, dict), "INVALID_SAVED_RECEIPT")
    return cast(Record, value)


def _receipt(parent: int, name: str, value: Record) -> None:
    """Expose a complete fsynced receipt without replacing an existing one."""
    pending = f".pending-{uuid4()}"
    _write(parent, pending, _json_bytes(value))
    # Link is atomic and exclusive. Remove the temporary name before trusting the file.
    os.link(pending, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
    os.unlink(pending, dir_fd=parent)
    os.fsync(parent)


def _attempt(source: Source, attempt: UUID) -> Record:
    return {
        "receipt_format": FORMAT,
        "state": "ATTEMPT_STARTED",
        "attempt_id": str(attempt),
        "attempt_started_at": http.now(),
        "profile": source.name,
        "dataset": source.dataset,
        "source_locator": source.url,
        "acquisition_method": "operator-triggered HTTPS GET",
        "policy_revision": POLICY_REVISION,
        "permission_ref": source.catalog,
        "rights_ref": LICENSE,
        "attribution": source.attribution,
    }


def _terminal(attempt: Record, state: str, request_state: str, **values: object) -> Record:
    return {
        **attempt,
        "state": state,
        "attempt_finished_at": http.now(),
        "request_state": request_state,
        "complete_payload_received": False,
        "raw_preserved": False,
        "import_eligible": False,
        "observation_id": None,
        **values,
    }


def _artifact(raw: bytes) -> Record:
    return {"sha256": hashlib.sha256(raw).hexdigest(), "byte_count": len(raw)}


def _publish(parent: int, intent: Record, response: http.Response) -> Record:
    record = {
        **intent,
        **_artifact(response.raw),
        "state": "CAPTURE_PRESERVED",
        "observation_id": str(uuid4()),
        "observed_at": response.completed_at,
        "response_completed_at": response.completed_at,
        "http_status": response.status,
        "response_headers": response.headers,
        "request_state": "SENT",
        "complete_payload_received": True,
        "raw_preserved": True,
        "import_eligible": False,
        "representation": "identity HTTP body after framing, exact parser bytes",
        "artifact": "capture/source.csv",
        "capture_receipt": "capture/observation.json",
    }
    with _child_dir(parent, "staging", create=True, fresh=True) as staging:
        _write(staging, "source.csv", response.raw)
        _write(staging, "observation.json", _json_bytes(record))
        _require(
            _read(staging, "source.csv", LIMIT) == response.raw
            and _json_read(staging, "observation.json") == record,
            "STAGING_VERIFICATION_FAILED",
        )
        os.fsync(staging)
        _require(not _exists(parent, "capture"), "CAPTURE_ALREADY_EXISTS")
        os.rename("staging", "capture", src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    return record


def _read_capture(parent: int, intent: Record, terminal: Record) -> tuple[Record, bytes]:
    _require(terminal.get("state") == "CAPTURE_PRESERVED", "NO_COMPLETED_CAPTURE")
    with _child_dir(parent, "capture") as capture:
        raw = _read(capture, "source.csv", LIMIT)
        observation = _json_read(capture, "observation.json")
    # Bind every preserved field, not only the raw digest, to the published terminal receipt.
    _require(
        all(terminal.get(k) == v for k, v in observation.items())
        and all(observation.get(k) == v for k, v in intent.items() if k != "state")
        and all(observation.get(k) == v for k, v in _artifact(raw).items()),
        "CAPTURE_INTEGRITY_MISMATCH",
    )
    token = observation.get("observation_id")
    _require(isinstance(token, str) and str(UUID(token)) == token, "INVALID_OBSERVATION_ID")
    observed = observation.get("observed_at")
    _require(
        isinstance(observed, str)
        and datetime.fromisoformat(observed).utcoffset() is not None
        and observation.get("response_completed_at") == observed
        and observation.get("complete_payload_received") is True
        and observation.get("request_state") == "SENT"
        and observation.get("http_status") == 200,
        "INVALID_OBSERVATION_PROVENANCE",
    )
    return observation, raw


def _validation(parent: int, source: Source, capture: Record, raw: bytes) -> Record:
    validation_id = str(uuid4())
    reason = None
    details: Record
    try:
        details = validate(source, raw)
        state = "VALIDATED" if details["record_count"] else "VALID_EMPTY"
    except SnapshotError as error:
        state, reason, details = "VALIDATION_REJECTED", str(error), {"record_count": None}
    result = {
        **capture,
        **details,
        "state": state,
        "reason": reason,
        "validation_id": validation_id,
        "validator": source.validator,
        "validated_at": http.now(),
        "native_profile": source.native_profile,
        "import_eligible": reason is None and source.native_profile is not None,
    }
    _receipt(parent, f"validation-{validation_id}.json", result)
    return result


def acquire(source: Source, store_name: str) -> Record:
    """Allocate durable intent, attempt one request, and validate the preserved capture."""
    _require(SOURCES.get(source.name) == source, "UNKNOWN_ACQUISITION_SOURCE")
    if not source.live:
        return {
            **profile_info(source),
            "state": "WITHHELD",
            "request_state": "NOT_SENT",
            "attempt_id": None,
            "observation_id": None,
            "import_eligible": False,
            "complete_payload_received": False,
            "raw_preserved": False,
        }
    with _store(store_name, create=True) as store:
        attempt_id = uuid4()
        with _child_dir(store, str(attempt_id), create=True, fresh=True) as parent:
            intent = _attempt(source, attempt_id)
            _receipt(parent, "attempt.json", intent)
            try:
                response = http.fetch(source.name)
            except http.TransportError as error:
                failure = _terminal(
                    intent,
                    "ACQUISITION_FAILED",
                    error.request_state,
                    reason=str(error),
                    http_status=error.status,
                    response_headers=error.headers,
                    response_completed_at=error.completed_at,
                    complete_payload_received=error.completed_at is not None,
                )
                _receipt(parent, "outcome.json", failure)
                return failure
            try:
                observation = _publish(parent, intent, response)
            except (OSError, AcquisitionError, ValueError):
                failure = _terminal(
                    intent,
                    "PRESERVATION_FAILED",
                    "SENT",
                    reason="CAPTURE_PUBLICATION_FAILED",
                    complete_payload_received=True,
                    http_status=response.status,
                    response_headers=response.headers,
                    response_completed_at=response.completed_at,
                    **_artifact(response.raw),
                )
                _receipt(parent, "outcome.json", failure)
                return failure
            terminal = {**observation, "attempt_finished_at": http.now()}
            try:
                _receipt(parent, "outcome.json", terminal)
            except OSError:
                # An uncertain marker must not result in a validation receipt on this path.
                return _terminal(
                    intent,
                    "PRESERVATION_FAILED",
                    "SENT",
                    reason="OUTCOME_PUBLICATION_FAILED",
                    complete_payload_received=True,
                    http_status=response.status,
                    response_headers=response.headers,
                    response_completed_at=response.completed_at,
                    **_artifact(response.raw),
                )
            return _validation(parent, source, *_read_capture(parent, intent, terminal))


def saved(store_name: str, attempt_id: UUID, *, revalidate: bool = False) -> Record:
    """Inspect a saved attempt read-only or append an offline validation receipt."""
    with _store(store_name) as store, _child_dir(store, str(attempt_id)) as parent:
        if not _exists(parent, "attempt.json"):
            _require(not revalidate, "NO_COMPLETED_CAPTURE")
            return {
                "state": "INCOMPLETE_ATTEMPT",
                "attempt_id": str(attempt_id),
                "observation_id": None,
                "import_eligible": False,
            }
        intent = _json_read(parent, "attempt.json")
        source = SOURCES.get(str(intent.get("profile")))
        _require(
            source is not None
            and intent.get("attempt_id") == str(attempt_id)
            and intent.get("dataset") == source.dataset
            and intent.get("source_locator") == source.url
            and intent.get("permission_ref") == source.catalog
            and intent.get("rights_ref") == LICENSE
            and intent.get("policy_revision") == POLICY_REVISION
            and intent.get("receipt_format") == FORMAT,
            "INVALID_SAVED_ATTEMPT",
        )
        assert source is not None
        if not _exists(parent, "outcome.json"):
            _require(not revalidate, "NO_COMPLETED_CAPTURE")
            return {
                **intent,
                "state": "INCOMPLETE_ATTEMPT",
                "observation_id": None,
                "import_eligible": False,
                "staging_present": _exists(parent, "staging"),
                "unconfirmed_capture_present": _exists(parent, "capture"),
            }
        terminal = _json_read(parent, "outcome.json")
        _require(
            all(terminal.get(k) == v for k, v in intent.items() if k != "state"),
            "OUTCOME_INTEGRITY_MISMATCH",
        )
        if terminal.get("state") != "CAPTURE_PRESERVED":
            _require(not revalidate, "NO_COMPLETED_CAPTURE")
            return {**terminal, "import_eligible": False}
        observation, raw = _read_capture(parent, intent, terminal)
        if revalidate:
            # Re-establish durability if a process died after the terminal link but before fsync.
            with _child_dir(parent, "capture") as capture:
                os.fsync(capture)
            os.fsync(parent)
            return _validation(parent, source, observation, raw)
        validations = []
        for name in sorted(os.listdir(parent)):
            if re.fullmatch(r"validation-[0-9a-f-]{36}\.json", name):
                item = _json_read(parent, name)
                _require(
                    all(
                        item.get(k) == v
                        for k, v in observation.items()
                        if k not in {"state", "import_eligible"}
                    )
                    and name == f"validation-{item.get('validation_id')}.json",
                    "VALIDATION_INTEGRITY_MISMATCH",
                )
                validations.append(item)
        return {**terminal, "validations": validations}
