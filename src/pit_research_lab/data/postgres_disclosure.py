"""Transactional custody of TWSE Dataset 18415 disclosure observations."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from psycopg import Connection

from .disclosure import (
    DATASET,
    PARSER_VERSION,
    SOURCE,
    DisclosureRow,
    DisclosureSnapshot,
    parse_disclosure,
)
from .postgres import (
    DB,
    DataError,
    Occurrence,
    Row,
    Target,
    _occurrence_provenance,
    _require,
    _require_schema,
    _store_artifact,
    _transaction,
)


@dataclass(frozen=True)
class DisclosureOccurrence(Occurrence):
    """A disclosure occurrence ID, in a namespace separate from measurements."""

    acquisition_verified: bool = False
    rights_ref: str | None = None


@dataclass(frozen=True)
class DisclosureResult:
    observation_type: Literal["disclosure"]
    dataset: str
    occurrence_id: UUID
    artifact_digest: str
    bytes: int
    rows: int
    observed_at: datetime | None
    ingest_at: datetime
    parser_version: str
    rights_state: str
    status: Literal["IMPORTED", "ALREADY_PRESENT"]


def _metadata(snapshot: DisclosureSnapshot, occurrence: DisclosureOccurrence) -> Row:
    observed, ref = _occurrence_provenance(occurrence)
    _require(type(occurrence.acquisition_verified) is bool, "INVALID_ACQUISITION_STATUS")
    _require(
        not occurrence.acquisition_verified or ref is not None,
        "VERIFIED_ACQUISITION_REQUIRES_REFERENCE",
    )
    _require(
        snapshot.rows or occurrence.acquisition_verified, "EMPTY_REQUIRES_VERIFIED_ACQUISITION"
    )
    rights_ref = occurrence.rights_ref
    if occurrence.source_scope == "TWSE_REPORTED":
        _require(occurrence.source_locator == SOURCE, "UNSUPPORTED_DISCLOSURE_SOURCE")
        _require(ref is not None and bool(ref.strip()), "DISCLOSURE_OBSERVATION_REFERENCE_REQUIRED")
        _require(
            isinstance(rights_ref, str) and bool(rights_ref.strip()) and len(rights_ref) <= 2048,
            "DISCLOSURE_RIGHTS_REFERENCE_REQUIRED",
        )
    else:
        _require(rights_ref is None, "SYNTHETIC_DISCLOSURE_RIGHTS_REFERENCE")
    return (
        DATASET,
        snapshot.digest,
        occurrence.source_scope,
        PARSER_VERSION,
        occurrence.source_locator,
        observed,
        ref,
        occurrence.acquisition_verified,
        rights_ref,
        len(snapshot.rows),
    )


def _row(row: DisclosureRow) -> Row:
    return (
        row.ordinal,
        row.first_line,
        row.last_line,
        list(row.fields),
        row.report_date.value,
        row.report_date.status,
        row.reported_date.value,
        row.reported_date.status,
        row.reported_time.value,
        row.reported_time.status,
        row.event_date.value,
        row.event_date.status,
    )


def _verify(
    db: DB,
    snapshot: DisclosureSnapshot,
    occurrence_id: UUID,
    metadata: Row,
    status: Literal["IMPORTED", "ALREADY_PRESENT"],
) -> DisclosureResult | None:
    db.execute(
        """SELECT o.dataset, o.digest, o.source_scope, o.parser_version, o.source_locator,
                  o.observed_at, o.observation_ref, o.acquisition_verified, o.rights_ref,
                  o.row_count, a.raw, octet_length(a.raw), o.ingest_at, o.rights_state
           FROM pitlab.disclosure_observation o JOIN pitlab.source_artifact a USING (digest)
           WHERE o.occurrence_id = %s""",
        (occurrence_id,),
    )
    existing = db.fetchone()
    if existing is None:
        return None
    _require(existing[:10] == metadata, "DISCLOSURE_OCCURRENCE_CONFLICT")
    _require(existing[10:12] == (snapshot.raw, len(snapshot.raw)), "DISCLOSURE_ARTIFACT_CONFLICT")
    ingest_at, rights_state = existing[12:]
    _require(
        isinstance(ingest_at, datetime)
        and ingest_at.utcoffset() is not None
        and rights_state
        == ("SYNTHETIC_FIXTURE" if metadata[2] == "SYNTHETIC" else "LICENSE_EVIDENCE_RECORDED"),
        "DISCLOSURE_CUSTODY_METADATA_CONFLICT",
    )
    db.execute(
        """SELECT ordinal, first_line, last_line, raw_fields, report_date, report_date_status,
                  reported_date, reported_date_status, reported_time, reported_time_status,
                  event_date, event_date_status
           FROM pitlab.disclosure_row WHERE occurrence_id = %s ORDER BY ordinal""",
        (occurrence_id,),
    )
    actual = db.fetchall()
    _require(len(actual) == len(snapshot.rows), "INCOMPLETE_DISCLOSURE_OCCURRENCE")
    for stored, row in zip(actual, snapshot.rows, strict=True):
        _require(stored == _row(row), "DISCLOSURE_ROW_LOCATOR_OR_CONTENT_CONFLICT")
    return DisclosureResult(
        "disclosure",
        DATASET,
        occurrence_id,
        metadata[1],
        len(snapshot.raw),
        len(actual),
        metadata[5],
        ingest_at,
        PARSER_VERSION,
        rights_state,
        status,
    )


def _checked_metadata(snapshot: DisclosureSnapshot, occurrence: DisclosureOccurrence) -> Row:
    _require(parse_disclosure(snapshot.raw) == snapshot, "DISCLOSURE_PROJECTION_CONFLICT")
    return _metadata(snapshot, occurrence)


def reconcile_disclosure(
    connection: Connection[Any],
    target: Target,
    snapshot: DisclosureSnapshot,
    occurrence: DisclosureOccurrence,
) -> DisclosureResult | None:
    """Compare the complete committed occurrence, or return None if it is absent."""
    metadata = _checked_metadata(snapshot, occurrence)
    with _transaction(connection, target) as db:
        _require(_require_schema(db) == 2, "DISCLOSURE_SCHEMA_REVISION_2_REQUIRED")
        return _verify(db, snapshot, occurrence.occurrence_id, metadata, "ALREADY_PRESENT")


def import_disclosure(
    connection: Connection[Any],
    target: Target,
    snapshot: DisclosureSnapshot,
    occurrence: DisclosureOccurrence,
) -> DisclosureResult:
    """Commit valid disclosure custody and return a receipt after transaction commit."""
    metadata = _checked_metadata(snapshot, occurrence)
    with _transaction(connection, target) as db:
        _require(_require_schema(db) == 2, "DISCLOSURE_SCHEMA_REVISION_2_REQUIRED")
        _store_artifact(db, metadata[1], snapshot.raw)
        db.execute(
            """INSERT INTO pitlab.disclosure_observation (
                   occurrence_id, dataset, digest, source_scope, parser_version, source_locator,
                   observed_at, observation_ref, acquisition_verified, rights_ref, row_count
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (occurrence.occurrence_id, *metadata),
        )
        status: Literal["IMPORTED", "ALREADY_PRESENT"] = "ALREADY_PRESENT"
        if db.rowcount == 1:
            status = "IMPORTED"
            if snapshot.rows:
                db.executemany(
                    """INSERT INTO pitlab.disclosure_row (
                           occurrence_id, ordinal, first_line, last_line, raw_fields,
                           report_date, report_date_status, reported_date, reported_date_status,
                           reported_time, reported_time_status, event_date, event_date_status
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    [(occurrence.occurrence_id, *_row(row)) for row in snapshot.rows],
                )
        result = _verify(db, snapshot, occurrence.occurrence_id, metadata, status)
        if result is None:
            raise DataError("DISCLOSURE_OCCURRENCE_NOT_WRITTEN")
        return result
