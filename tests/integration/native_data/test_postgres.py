"""Physical PostgreSQL tests. Only disposable loopback targets are accepted."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest

from pit_research_lab.data.postgres import (
    DataError,
    Occurrence,
    import_snapshot,
    migrate,
    reconcile_snapshot,
)
from pit_research_lab.data.twse import ReportedRow, parse_snapshot

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/twse"
TABLES = ("source_artifact", "source_snapshot", "reported_version", "source_row")


def specimen(name="revenue"):
    profile = "OD-02" if name == "revenue" else "OD-01"
    path = next(FIXTURES.glob(f"*-{name}.csv"))
    return parse_snapshot(profile, path.read_bytes()), Occurrence(uuid4(), "SYNTHETIC", path.name)


def counts(connection):
    return tuple(
        connection.execute(f"SELECT count(*) FROM pitlab.{table}").fetchone()[0] for table in TABLES
    )


def test_target_migration_roles_and_old_lineage_refusal(pg, open_db):
    with open_db(pg.admin) as admin:
        target = pg.target(pg.admin)
        assert migrate(admin, target) == "ALREADY_APPLIED"
        with pytest.raises(DataError, match="WRONG_DATABASE_TARGET"):
            migrate(admin, replace(target, database=pg.restore["dbname"]))
    with open_db(pg.restore, autocommit=True) as other:
        assert other.execute("SELECT to_regnamespace('pitlab')").fetchone() == (None,)
        other.execute("CREATE TABLE public.f4_d1_artifact (old_payload text)")
        try:
            with pytest.raises(DataError, match="INCOMPATIBLE_NONEMPTY_DATABASE"):
                migrate(other, pg.target(pg.restore))
            assert other.execute("SELECT to_regnamespace('pitlab')").fetchone() == (None,)
        finally:
            other.execute("DROP TABLE public.f4_d1_artifact")
    with (
        open_db(pg.writer, autocommit=True) as writer,
        open_db(pg.reader, autocommit=True) as reader,
    ):
        for connection in (writer, reader):
            assert connection.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user"
            ).fetchone() == (False, False, False)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("INSERT INTO pitlab.source_artifact VALUES ('wrong', ''::bytea)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("UPDATE pitlab.reported_version SET issuer_code = '9999'")
        snapshot, occurrence = specimen()
        with pytest.raises(DataError, match="WRONG_DATABASE_TARGET"):
            import_snapshot(writer, pg.target(pg.reader), snapshot, occurrence)
        assert reconcile_snapshot(writer, pg.target(pg.writer), snapshot, occurrence) is None


def test_commit_both_profiles_typed_values_and_source_locators(pg, open_db):
    with (
        open_db(pg.writer, autocommit=True) as writer,
        open_db(pg.reader, autocommit=True) as reader,
    ):
        writer.execute("SET TIME ZONE 'America/New_York'")
        target = pg.target(pg.writer)
        before = counts(reader)
        issuer, oi = specimen("issuer")
        revenue, orev = specimen()
        orev = replace(
            orev,
            observed_at=datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=1),
            observation_ref="synthetic observation",
        )
        assert import_snapshot(writer, target, issuer, oi).rows == 1
        assert import_snapshot(writer, target, revenue, orev).rows == 3
        after = counts(reader)
        assert tuple(b - a for a, b in zip(before[1::2], after[1::2], strict=True)) == (2, 4)
        records = reader.execute(
            """SELECT issuer_code, reported_amount, amount_state, period_start, period_end,
                      report_date, ordinal, first_line, last_line, raw_fields->>5,
                      qualification, available_at, publication_at, financial_semantics,
                      currency, unit, multiplier, reporting_scope, accounting_basis, normalized_amount
               FROM pitlab.source_row r JOIN pitlab.reported_version v
                 USING (version_id, issuer_code, period_key, profile, source_scope)
               WHERE occurrence_id = %s ORDER BY ordinal""",
            (orev.occurrence_id,),
        ).fetchall()
        assert [row[:3] for row in records] == [
            ("000007", Decimal("-9"), "PRESENT"),
            ("000008", Decimal("0"), "PRESENT"),
            ("000009", None, "MISSING"),
        ]
        for row in records:
            assert row[3:6] == (date(1999, 12, 1), date(2000, 1, 1), date(1999, 12, 31))
            assert row[10:] == ("UNQUALIFIED", None, None, "AS_REPORTED_UNRESOLVED", *(None,) * 6)
        assert [row[6:10] for row in records] == [(1, 2, 3, "-9"), (2, 4, 4, "0"), (3, 5, 5, "")]
        assert reader.execute(
            """SELECT issuer_code, incorporated, listed, attributes->>'registration', raw_fields->>28
               FROM pitlab.source_row JOIN pitlab.reported_version
                   USING (version_id, issuer_code, period_key, profile, source_scope)
               WHERE occurrence_id = %s""",
            (oi.occurrence_id,),
        ).fetchone() == ("0027", date(1946, 5, 1), date(1962, 2, 9), "00000000", "　raw　")
        for snap, occurrence in ((issuer, oi), (revenue, orev)):
            actual = reader.execute(
                """SELECT raw, s.digest, rights_state, ingest_at, observed_at, observation_ref, s.row_count
                   FROM pitlab.source_snapshot s JOIN pitlab.source_artifact USING (digest)
                   WHERE occurrence_id = %s""",
                (occurrence.occurrence_id,),
            ).fetchone()
            assert actual[:3] == (snap.raw, sha256(snap.raw).hexdigest(), "SYNTHETIC_FIXTURE")
            assert isinstance(actual[3], datetime) and actual[3].tzinfo is not None
            observed_utc = datetime(2026, 11, 1, 6, 30, tzinfo=UTC) if snap is revenue else None
            assert actual[4:] == (observed_utc, occurrence.observation_ref, len(snap.rows))
        assert import_snapshot(writer, target, revenue, orev).status == "ALREADY_PRESENT"
        assert writer.execute("SHOW TimeZone").fetchone() == ("America/New_York",)
        print(
            "Independent SQL: two profiles; four rows; amounts -9, 0, NULL; exact BOM bytes; availability unknown"
        )


def test_idempotent_retry_distinct_occurrences_and_versions(pg, open_db, monkeypatch):
    original, occurrence = specimen()
    target = pg.target(pg.writer)
    raw = original.raw.replace(b",-9,", b",+17,")
    assert raw != original.raw
    changed = parse_snapshot("OD-02", raw)
    with open_db(pg.writer) as writer, open_db(pg.reader, autocommit=True) as reader:
        assert import_snapshot(writer, target, original, occurrence).status == "IMPORTED"
        before = counts(reader)
        assert import_snapshot(writer, target, original, occurrence).status == "ALREADY_PRESENT"
        assert counts(reader) == before
        other = replace(occurrence, occurrence_id=uuid4())
        assert import_snapshot(writer, target, original, other).status == "IMPORTED"
        assert counts(reader) == (before[0], before[1] + 1, before[2], before[3] + 3)
        before = counts(reader)
        with pytest.raises(DataError, match="OCCURRENCE_CONTENT_CONFLICT"):
            import_snapshot(writer, target, changed, occurrence)
        assert counts(reader) == before
        with monkeypatch.context() as mock:
            existing_id = original.rows[0].version_identity("OD-02", "SYNTHETIC")
            actual_identity = ReportedRow.version_identity
            mock.setattr(
                ReportedRow,
                "version_identity",
                lambda row, *args: (
                    existing_id if row.issuer_code == "000007" else actual_identity(row, *args)
                ),
            )
            with pytest.raises(DataError, match="VERSION_CONTENT_CONFLICT"):
                import_snapshot(writer, target, changed, replace(other, occurrence_id=uuid4()))
            assert counts(reader) == before
        latest = replace(other, occurrence_id=uuid4())
        assert import_snapshot(writer, target, changed, latest).status == "IMPORTED"
        reported = reader.execute(
            """SELECT r.occurrence_id, v.reported_amount, r.available_at, r.qualification
               FROM pitlab.source_row r JOIN pitlab.reported_version v USING (version_id)
               WHERE r.issuer_code = '000007' AND r.occurrence_id IN (%s, %s)""",
            (occurrence.occurrence_id, latest.occurrence_id),
        ).fetchall()
        assert set(reported) == {
            (occurrence.occurrence_id, Decimal("-9"), None, "UNQUALIFIED"),
            (latest.occurrence_id, Decimal("17"), None, "UNQUALIFIED"),
        }


def test_concurrent_retry_commits_the_occurrence_once(pg, open_db):
    snapshot, occurrence = specimen()
    target = pg.target(pg.writer)

    def again():
        with open_db(pg.writer) as writer:
            return import_snapshot(writer, target, snapshot, occurrence)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(again)
        second = pool.submit(again)
        assert {first.result(timeout=20).status, second.result(timeout=20).status} == {
            "IMPORTED",
            "ALREADY_PRESENT",
        }
    with open_db(pg.reader) as reader:
        assert reader.execute(
            "SELECT count(*) FROM pitlab.source_row WHERE occurrence_id = %s",
            (occurrence.occurrence_id,),
        ).fetchone() == (3,)


def test_rollback_and_constraint_checks(pg, open_db):
    snapshot, occurrence = specimen()
    target = pg.target(pg.writer)
    with open_db(pg.admin, autocommit=True) as admin, open_db(pg.reader, autocommit=True) as reader:
        before = counts(reader)
        admin.execute("""
            CREATE FUNCTION pitlab.test_fail_row() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.ordinal = 2 THEN RAISE EXCEPTION 'synthetic failure'; END IF;
            RETURN NEW; END $$;
            CREATE TRIGGER test_fail_row BEFORE INSERT ON pitlab.source_row
            FOR EACH ROW EXECUTE FUNCTION pitlab.test_fail_row();
        """)
        try:
            with open_db(pg.writer) as writer, pytest.raises(DataError, match="POSTGRES_P0001"):
                import_snapshot(writer, target, snapshot, occurrence)
            assert counts(reader) == before
        finally:
            admin.execute(
                "DROP TRIGGER test_fail_row ON pitlab.source_row; DROP FUNCTION pitlab.test_fail_row()"
            )
        with open_db(pg.writer) as writer:
            assert import_snapshot(writer, target, snapshot, occurrence).rows == 3
        with pytest.raises(psycopg.errors.UniqueViolation):
            admin.execute(
                "INSERT INTO pitlab.source_artifact SELECT * FROM pitlab.source_artifact LIMIT 1"
            )
        with pytest.raises(psycopg.errors.UniqueViolation):
            admin.execute(
                """INSERT INTO pitlab.source_row (
                       occurrence_id, ordinal, first_line, last_line, profile, source_scope,
                       issuer_code, period_key, version_id, raw_fields, report_date
                   ) SELECT occurrence_id, 99, first_line, last_line, profile, source_scope,
                            issuer_code, period_key, version_id, raw_fields, report_date
                     FROM pitlab.source_row LIMIT 1"""
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            admin.execute("UPDATE pitlab.source_row SET version_id = %s", ("a" * 64,))
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute("UPDATE pitlab.source_row SET available_at = clock_timestamp()")
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute("UPDATE pitlab.source_artifact SET raw = 'changed'")
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute(
                "UPDATE pitlab.reported_version SET reported_amount = 0.25 WHERE profile = 'OD-02'"
            )


@pytest.mark.parametrize("committed", [True, False])
def test_device_reconnect_after_acknowledgement_loss(pg, open_db, committed):
    snapshot, occurrence = specimen()
    target = pg.target(pg.writer)
    with open_db(pg.reader, autocommit=True) as observer:

        class InterruptedConnection(psycopg.Connection):
            @contextmanager
            def transaction(self, *args, **kwargs):
                with super().transaction(*args, **kwargs) as transaction:
                    yield transaction
                    assert observer.execute(
                        "SELECT count(*) FROM pitlab.source_snapshot WHERE occurrence_id = %s",
                        (occurrence.occurrence_id,),
                    ).fetchone() == (0,)
                    if not committed:
                        raise psycopg.OperationalError(
                            "synthetic acknowledgement unavailable before commit"
                        )
                raise psycopg.OperationalError(
                    "synthetic acknowledgement unavailable after real commit"
                )

        with open_db(pg.writer, connection_type=InterruptedConnection) as faulted:
            with pytest.raises(DataError, match="CONNECTION_OUTCOME_UNKNOWN"):
                import_snapshot(faulted, target, snapshot, occurrence)
    with open_db(pg.writer) as reconnected:
        found = reconcile_snapshot(reconnected, target, snapshot, occurrence)
        assert (found is not None) == committed
        retry = import_snapshot(reconnected, target, snapshot, occurrence)
        assert retry.status == ("ALREADY_PRESENT" if committed else "IMPORTED")
        assert reconcile_snapshot(reconnected, target, snapshot, occurrence).rows == 3
    print(f"Injected acknowledgement error, independently reconciled committed={committed}")


def test_native_dump_restore_exact_values_and_retry(pg, open_db, tools_env, tmp_path):
    snapshot, occurrence = specimen()
    with open_db(pg.writer) as writer:
        assert import_snapshot(writer, pg.target(pg.writer), snapshot, occurrence).rows == 3
    with open_db(pg.restore) as destination:
        assert destination.execute("SELECT to_regnamespace('pitlab')").fetchone() == (None,)
    tool_root = os.environ.get("PITLAB_TEST_PG_BIN")
    dump_tool, restore_tool = (
        str(Path(tool_root) / name) if tool_root else name for name in ("pg_dump", "pg_restore")
    )
    backup = tmp_path / "native-synthetic.dump"
    with backup.open("wb") as output:
        dumped = subprocess.run(
            [dump_tool, "--format=custom", "--no-password", "--dbname", pg.admin["dbname"]],
            env=tools_env(),
            stdout=output,
            stderr=subprocess.PIPE,
            timeout=60,
        )
    assert dumped.returncode == 0, "native pg_dump failed"
    assert backup.read_bytes().startswith(b"PGDMP")
    with backup.open("rb") as source:
        restored = subprocess.run(
            [
                restore_tool,
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-acl",
                "--no-password",
                "--dbname",
                pg.restore["dbname"],
            ],
            env=tools_env(),
            stdin=source,
            capture_output=True,
            timeout=60,
        )
    assert restored.returncode == 0, "native pg_restore failed"
    with open_db(pg.restore) as admin:
        pg.grant_access(admin)
    with open_db(pg.reader) as original, open_db(pg.restored(pg.reader)) as independent:
        for table in (*TABLES, "schema_version"):
            query = (
                f"SELECT * FROM pitlab.{table} ORDER BY 1, 2"
                if table != "schema_version"
                else "SELECT version FROM pitlab.schema_version"
            )
            assert original.execute(query).fetchall() == independent.execute(query).fetchall()
        assert independent.execute(
            "SELECT bool_and(digest = encode(sha256(raw), 'hex')) FROM pitlab.source_artifact"
        ).fetchone() == (True,)
        print("pg_dump and pg_restore exits 0; restored independent counts", counts(independent))
    with (
        open_db(pg.restore, autocommit=True) as admin,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        admin.execute("UPDATE pitlab.source_row SET qualification = 'SYNTHETIC_UNFOUNDED'")
    with open_db(pg.restored(pg.writer)) as writer:
        retry = import_snapshot(writer, pg.target(pg.restored(pg.writer)), snapshot, occurrence)
        assert retry.status == "ALREADY_PRESENT"
