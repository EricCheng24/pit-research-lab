"""Explicit PostgreSQL transactions for reported, unqualified source snapshots."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib.resources import files
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg import Connection, Cursor
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from .twse import PARSER_VERSION, ReportedRow, Scope, Snapshot, parse_snapshot

RESEARCH_DATABASE = "PIT Research Lab native data"
DISPOSABLE_DATABASE = "PIT Research Lab disposable test"
Version = tuple[Any, ...]
Row = tuple[Any, ...]
DB = Cursor[tuple[Any, ...]]
SchemaRevision = Literal[1, 2]


class DataError(ValueError):
    """Safe error category. No DSN, credentials, or source row values."""


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise DataError(reason)


@dataclass(frozen=True)
class Target:
    database: str
    role: str
    server_port: int
    database_comment: str = RESEARCH_DATABASE


@dataclass(frozen=True)
class Occurrence:
    occurrence_id: UUID
    source_scope: Scope
    source_locator: str
    observed_at: datetime | None = None
    observation_ref: str | None = None


@dataclass(frozen=True)
class ImportResult:
    occurrence_id: UUID
    artifact_digest: str
    rows: int
    distinct_versions: int
    status: Literal["IMPORTED", "ALREADY_PRESENT"]


def _target(db: DB, target: Target) -> None:
    requested = (
        target.database,
        target.role,
        target.role,
        target.server_port,
        target.database_comment,
    )
    _require(
        target.database_comment in (RESEARCH_DATABASE, DISPOSABLE_DATABASE),
        "INVALID_EXPECTED_TARGET",
    )
    db.execute(
        """SELECT current_database(), current_user, session_user, current_setting('port')::integer,
                  shobj_description(oid, 'pg_database')
           FROM pg_catalog.pg_database WHERE datname = current_database()"""
    )
    _require(db.fetchone() == requested, "WRONG_DATABASE_TARGET")


@contextmanager
def _transaction(connection: Connection[Any], target: Target) -> Iterator[DB]:
    # Owning the transaction boundary makes successful return commit-aware.
    _require(
        connection.info.transaction_status == TransactionStatus.IDLE, "IDLE_CONNECTION_REQUIRED"
    )
    try:
        with connection.transaction(), connection.cursor(row_factory=tuple_row) as db:
            db.execute("SET LOCAL search_path = pg_catalog, pg_temp")
            db.execute("SET LOCAL TIME ZONE 'UTC'")
            _target(db, target)
            yield db
    except psycopg.Error as error:
        raise DataError("POSTGRES_" + (error.sqlstate or "CONNECTION_OUTCOME_UNKNOWN")) from None


def _schema_present(db: DB) -> bool:
    db.execute("SELECT to_regnamespace('pitlab')")
    return db.fetchone() != (None,)


def _require_schema(db: DB) -> SchemaRevision:
    db.execute(
        """SELECT relname, relkind FROM pg_class
           WHERE relnamespace = to_regnamespace('pitlab')
             AND relname IN ('schema_version', 'source_artifact', 'source_snapshot',
                             'reported_version', 'source_row',
                             'disclosure_observation', 'disclosure_row')"""
    )
    tables: dict[str, str] = dict(db.fetchall())
    base = {
        "schema_version",
        "source_artifact",
        "source_snapshot",
        "reported_version",
        "source_row",
    }
    extended = base | {"disclosure_observation", "disclosure_row"}
    _require(
        set(tables) in (base, extended) and all(kind == "r" for kind in tables.values()),
        "INCOMPATIBLE_SCHEMA",
    )
    db.execute(
        """SELECT EXISTS (
               SELECT 1 FROM pg_attribute
               WHERE attrelid = 'pitlab.schema_version'::regclass AND attname = 'version'
                 AND atttypid = 'integer'::regtype AND NOT attisdropped
           )"""
    )
    _require(db.fetchone() == (True,), "INCOMPATIBLE_SCHEMA")
    db.execute("SELECT version FROM pitlab.schema_version LIMIT 2")
    revisions = db.fetchall()
    if revisions == [(1,)] and set(tables) == base:
        return 1
    if revisions == [(2,)] and set(tables) == extended:
        return 2
    raise DataError("INCOMPATIBLE_SCHEMA")


def _require_fresh(db: DB) -> None:
    db.execute(
        """SELECT EXISTS (
               SELECT 1 FROM pg_catalog.pg_namespace
               WHERE nspname NOT IN ('public', 'information_schema') AND nspname !~ '^pg_'
           ) OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_class WHERE relnamespace = 'public'::regnamespace
           ) OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_proc WHERE pronamespace = 'public'::regnamespace
           ) OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_type WHERE typnamespace = 'public'::regnamespace
           ) OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_extension WHERE extname <> 'plpgsql'
           )"""
    )
    _require(db.fetchone() == (False,), "INCOMPATIBLE_NONEMPTY_DATABASE")


def schema_revision(connection: Connection[Any], target: Target) -> SchemaRevision:
    """Identify the supported native schema on an explicit target without changing it."""
    with _transaction(connection, target) as db:
        return _require_schema(db)


def migrate(
    connection: Connection[Any], target: Target, *, revision: SchemaRevision | None = None
) -> Literal["APPLIED", "ALREADY_APPLIED"]:
    """Initialize Native v1 by default. Require an explicit request to apply revision 2."""
    _require(revision in (None, 1, 2), "UNSUPPORTED_SCHEMA_REVISION")
    with _transaction(connection, target) as db:
        db.execute("SELECT pg_advisory_xact_lock(18415, 1)")
        if _schema_present(db):
            actual = _require_schema(db)
            if revision is None or actual == revision:
                return "ALREADY_APPLIED"
            _require(actual < revision, "SCHEMA_DOWNGRADE_UNSUPPORTED")
        else:
            _require_fresh(db)
            db.execute(files(__package__).joinpath("native_v1.sql").read_text(encoding="utf-8"))
        if revision == 2:
            db.execute(files(__package__).joinpath("native_v2.sql").read_text(encoding="utf-8"))
        _require(_require_schema(db) == (revision or 1), "INCOMPATIBLE_SCHEMA")
        return "APPLIED"


def _occurrence_provenance(occurrence: Occurrence) -> tuple[datetime | None, str | None]:
    _require(type(occurrence.occurrence_id) is UUID, "OCCURRENCE_UUID_REQUIRED")
    _require(occurrence.source_scope in ("SYNTHETIC", "TWSE_REPORTED"), "UNKNOWN_SOURCE_SCOPE")
    _require(0 < len(occurrence.source_locator) <= 2048, "INVALID_SOURCE_LOCATOR")
    ref = occurrence.observation_ref
    _require(ref is None or 0 < len(ref) <= 2048, "INVALID_OBSERVATION_REFERENCE")
    observed = occurrence.observed_at
    _require(
        observed is None
        or (
            isinstance(observed, datetime) and observed.utcoffset() is not None and ref is not None
        ),
        "OBSERVATION_REQUIRES_AWARE_TIME_AND_REFERENCE",
    )
    return observed.astimezone(UTC) if observed is not None else None, ref


def _metadata(snapshot: Snapshot, occurrence: Occurrence) -> Row:
    observed, ref = _occurrence_provenance(occurrence)
    return (
        snapshot.digest,
        snapshot.profile,
        occurrence.source_scope,
        PARSER_VERSION,
        occurrence.source_locator,
        observed,
        ref,
        len(snapshot.rows),
    )


def _store_artifact(db: DB, digest: str, raw: bytes) -> None:
    db.execute(
        "INSERT INTO pitlab.source_artifact (digest, raw) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (digest, raw),
    )


def _version(snapshot: Snapshot, scope: Scope, row: ReportedRow) -> Version:
    return (
        row.version_identity(snapshot.profile, scope),
        snapshot.profile,
        scope,
        row.issuer_code,
        row.period_start,
        row.period_end,
        row.amount,
        row.incorporated,
        row.listed,
        dict(row.attributes),
    )


def _row(version: Version, row: ReportedRow) -> Row:
    return (
        row.ordinal,
        row.first_line,
        row.last_line,
        row.issuer_code,
        row.period_start or date.min,
        version[0],
        list(row.fields),
        row.report_date,
    )


def _find_snapshot(db: DB, occurrence_id: UUID) -> Row | None:
    db.execute(
        """SELECT s.digest, s.profile, s.source_scope, s.parser_version, s.source_locator,
                  s.observed_at, s.observation_ref, s.row_count, a.raw
           FROM pitlab.source_snapshot s
           JOIN pitlab.source_artifact a USING (digest)
           WHERE s.occurrence_id = %s""",
        (occurrence_id,),
    )
    return db.fetchone()


def _verify(
    db: DB,
    snapshot: Snapshot,
    occurrence: Occurrence,
    metadata: Row,
    versions: list[Version],
    status: Literal["IMPORTED", "ALREADY_PRESENT"],
) -> ImportResult | None:
    existing = _find_snapshot(db, occurrence.occurrence_id)
    if existing is None:
        return None
    _require(existing == (*metadata, snapshot.raw), "OCCURRENCE_CONTENT_CONFLICT")
    db.execute(
        """SELECT r.ordinal, r.first_line, r.last_line, r.issuer_code, r.period_key,
                  r.version_id, r.raw_fields, r.report_date,
                  v.version_id, v.profile, v.source_scope, v.issuer_code, v.period_start,
                  v.period_end, v.reported_amount, v.incorporated, v.listed, v.attributes
           FROM pitlab.source_row r JOIN pitlab.reported_version v USING (version_id)
           WHERE r.occurrence_id = %s ORDER BY r.ordinal""",
        (occurrence.occurrence_id,),
    )
    actual = db.fetchall()
    _require(len(actual) == len(versions), "INCOMPLETE_OCCURRENCE")
    for stored, version, raw_row in zip(actual, versions, snapshot.rows, strict=True):
        _require(stored[8:] == version, "VERSION_CONTENT_CONFLICT")
        _require(stored[:8] == _row(version, raw_row), "ROW_LOCATOR_OR_CONTENT_CONFLICT")
    return ImportResult(
        occurrence.occurrence_id,
        snapshot.digest,
        len(actual),
        len({version[0] for version in versions}),
        status,
    )


def _checked_snapshot(snapshot: Snapshot) -> Snapshot:
    # Rebuilding protects a public typed object from becoming its own validation.
    parsed = parse_snapshot(snapshot.profile, snapshot.raw)
    _require(parsed == snapshot, "SNAPSHOT_CONTENT_CONFLICT")
    return parsed


def reconcile_snapshot(
    connection: Connection[Any],
    target: Target,
    snapshot: Snapshot,
    occurrence: Occurrence,
) -> ImportResult | None:
    """After reconnect, compare the complete committed occurrence; None means absent."""
    snapshot = _checked_snapshot(snapshot)
    metadata = _metadata(snapshot, occurrence)
    versions = [_version(snapshot, occurrence.source_scope, row) for row in snapshot.rows]
    with _transaction(connection, target) as db:
        _require_schema(db)
        return _verify(db, snapshot, occurrence, metadata, versions, "ALREADY_PRESENT")


def import_snapshot(
    connection: Connection[Any],
    target: Target,
    snapshot: Snapshot,
    occurrence: Occurrence,
) -> ImportResult:
    """Commit one complete snapshot. Reconcile its UUID after any unknown outcome."""
    snapshot = _checked_snapshot(snapshot)
    metadata = _metadata(snapshot, occurrence)
    versions = [_version(snapshot, occurrence.source_scope, row) for row in snapshot.rows]
    with _transaction(connection, target) as db:
        _require_schema(db)
        _store_artifact(db, snapshot.digest, snapshot.raw)
        db.execute(
            """INSERT INTO pitlab.source_snapshot (
                   occurrence_id, digest, profile, source_scope, parser_version, source_locator,
                   observed_at, observation_ref, row_count
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (occurrence.occurrence_id, *metadata),
        )
        status: Literal["IMPORTED", "ALREADY_PRESENT"] = "ALREADY_PRESENT"
        if db.rowcount == 1:
            status = "IMPORTED"
            db.executemany(
                """INSERT INTO pitlab.reported_version (
                       version_id, profile, source_scope, issuer_code, period_start, period_end,
                       reported_amount, incorporated, listed, attributes
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING""",
                [
                    (*version[:-1], Jsonb(version[-1]))
                    for version in sorted(versions, key=lambda item: item[0])
                ],
            )
            source_rows = [
                _row(version, row) for version, row in zip(versions, snapshot.rows, strict=True)
            ]
            db.executemany(
                """INSERT INTO pitlab.source_row (
                       occurrence_id, profile, source_scope, ordinal, first_line, last_line,
                       issuer_code, period_key, version_id, raw_fields, report_date
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (
                        occurrence.occurrence_id,
                        snapshot.profile,
                        occurrence.source_scope,
                        *source_row[:6],
                        Jsonb(source_row[6]),
                        source_row[7],
                    )
                    for source_row in source_rows
                ],
            )
        result = _verify(db, snapshot, occurrence, metadata, versions, status)
        if result is None:
            raise DataError("OCCURRENCE_NOT_WRITTEN")
        return result
