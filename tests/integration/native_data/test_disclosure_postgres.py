"""Physical tests for the additive disclosure revision on separate disposable databases."""

import csv
import io
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from pit_research_lab.data import postgres, postgres_disclosure
from pit_research_lab.data.disclosure import DATASET, HEADERS, SOURCE, parse_disclosure
from pit_research_lab.data.postgres import (
    DISPOSABLE_DATABASE,
    DataError,
    Occurrence,
    import_snapshot,
    migrate,
    reconcile_snapshot,
    schema_revision,
)
from pit_research_lab.data.postgres_disclosure import (
    DisclosureOccurrence,
    import_disclosure,
    reconcile_disclosure,
)
from pit_research_lab.data.twse import parse_snapshot

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/twse"
MEASUREMENTS = ("source_artifact", "source_snapshot", "reported_version", "source_row")
DISCLOSURES = ("disclosure_observation", "disclosure_row")
NOTICE = (
    "1151205",
    "1151204",
    "090102",
    "0007",
    " 合成公司 ",
    ' 公告，「甲」" ',
    "02",
    "1160104",
    " 第一行\r\n第二行\n " + "長" * 5000,
)


def snapshot(*rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow(HEADERS)
    writer.writerows(rows)
    return parse_disclosure(stream.getvalue().encode("utf-8-sig"))


def occurrence():
    return DisclosureOccurrence(
        uuid4(),
        "SYNTHETIC",
        "synthetic/disclosure.csv",
        datetime(2026, 12, 5, 18, 0, tzinfo=timezone(timedelta(hours=8))),
        "synthetic acquisition",
        True,
    )


def inventory(connection, tables):
    all_rows = {}
    for table in tables:
        query = sql.SQL("SELECT * FROM pitlab.{} ORDER BY 1").format(sql.Identifier(table))
        if table in {"source_row", "disclosure_row"}:
            query += sql.SQL(", 2")
        all_rows[table] = connection.execute(query).fetchall()
    return all_rows


def grants(connection, pg):
    reader, writer = map(sql.Identifier, (pg.reader["user"], pg.writer["user"]))
    connection.execute(
        sql.SQL(
            "GRANT SELECT ON pitlab.disclosure_observation, pitlab.disclosure_row TO {}, {}"
        ).format(reader, writer)
    )
    connection.execute(
        sql.SQL(
            "GRANT INSERT ON pitlab.disclosure_observation, pitlab.disclosure_row TO {}"
        ).format(writer)
    )


def create_database(pg, open_db, suffix):
    name = pg.admin["dbname"] + suffix
    with open_db(pg.admin, autocommit=True) as admin:
        assert admin.execute(
            """SELECT current_database(), current_setting('port')::int, current_user,
                      shobj_description(oid, 'pg_database')
               FROM pg_database WHERE datname=current_database()"""
        ).fetchone() == (pg.admin["dbname"], pg.port, pg.admin["user"], DISPOSABLE_DATABASE)
        ident = sql.Identifier(name)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        admin.execute(
            sql.SQL("COMMENT ON DATABASE {} IS {}").format(ident, sql.Literal(DISPOSABLE_DATABASE))
        )
        admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(ident))
        admin.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                ident, sql.Identifier(pg.reader["user"]), sql.Identifier(pg.writer["user"])
            )
        )
    return pg.admin | {"dbname": name}


@pytest.fixture(scope="module")
def disclosure_pg(pg):
    # Reuse the validated disposable cluster and roles, with fresh, separate databases.
    from conftest import connect

    admin = create_database(pg, connect, "_dc")
    restore = create_database(pg, connect, "_dc_restore")
    reader = pg.reader | {"dbname": admin["dbname"]}
    writer = pg.writer | {"dbname": admin["dbname"]}
    extended = replace(pg, admin=admin, reader=reader, writer=writer, restore=restore)
    with connect(admin) as connection:
        assert migrate(connection, extended.target(admin)) == "APPLIED"
        extended.grant_access(connection)
    with connect(writer) as connection:
        for profile, filename in (("OD-01", "od01-issuer.csv"), ("OD-02", "od02-revenue.csv")):
            record = parse_snapshot(profile, (FIXTURES / filename).read_bytes())
            event = Occurrence(uuid4(), "SYNTHETIC", filename)
            assert (
                import_snapshot(connection, extended.target(writer), record, event).status
                == "IMPORTED"
            )
    with connect(reader, autocommit=True) as connection:
        before = inventory(connection, MEASUREMENTS)
        assert tuple(map(len, before.values())) == (2, 2, 4, 4)
        with pytest.raises(DataError, match="DISCLOSURE_SCHEMA_REVISION_2_REQUIRED"):
            reconcile_disclosure(
                connection, extended.target(reader), snapshot(NOTICE), occurrence()
            )

    with connect(admin) as connection:
        path = files(postgres.__package__).joinpath("native_v2.sql")
        original = path.read_text(encoding="utf-8")

        class InjectedRevision:
            def joinpath(self, filename):
                assert filename == "native_v2.sql"
                return self

            def read_text(self, *, encoding):
                assert encoding == "utf-8"
                return original + "\nSELECT 1 / 0;"

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(postgres, "files", lambda package: InjectedRevision())
            with pytest.raises(DataError, match="POSTGRES_22012"):
                migrate(connection, extended.target(admin), revision=2)
        assert schema_revision(connection, extended.target(admin)) == 1
        with connect(reader, autocommit=True) as check:
            assert inventory(check, MEASUREMENTS) == before
        assert migrate(connection, extended.target(admin), revision=2) == "APPLIED"
        with connection.transaction():
            grants(connection, extended)
    with connect(reader, autocommit=True) as connection:
        assert schema_revision(connection, extended.target(reader)) == 2
        assert inventory(connection, MEASUREMENTS) == before
        assert all(row[-1] == "UNQUALIFIED" for row in before["source_row"])
    return extended


def test_disclosure_migration(disclosure_pg, pg, open_db):
    fresh = create_database(pg, open_db, "_dc_fresh")
    with open_db(fresh, autocommit=True) as admin:
        target = pg.target(fresh)
        assert admin.execute("SELECT to_regnamespace('pitlab')").fetchone() == (None,)
        assert migrate(admin, target, revision=2) == "APPLIED"
        assert schema_revision(admin, target) == 2
        assert migrate(admin, target, revision=2) == "ALREADY_APPLIED"
        assert migrate(admin, target) == "ALREADY_APPLIED"
        with pytest.raises(DataError, match="SCHEMA_DOWNGRADE_UNSUPPORTED"):
            migrate(admin, target, revision=1)
        with pytest.raises(DataError, match="WRONG_DATABASE_TARGET"):
            migrate(admin, replace(target, database=pg.admin["dbname"]), revision=2)
        admin.execute("ALTER TABLE pitlab.disclosure_row RENAME TO incompatible_row")
        with pytest.raises(DataError, match="INCOMPATIBLE_SCHEMA"):
            migrate(admin, target, revision=2)
        assert admin.execute("SELECT version FROM pitlab.schema_version").fetchone() == (2,)
        assert admin.execute("SELECT to_regclass('pitlab.disclosure_row')").fetchone() == (None,)
    with open_db(disclosure_pg.reader) as reader:
        assert schema_revision(reader, disclosure_pg.target(disclosure_pg.reader)) == 2


def test_disclosure_full_roundtrip_and_retry(disclosure_pg, open_db):
    db = disclosure_pg
    first = snapshot(
        NOTICE,
        (*NOTICE[:5], "第二則", *NOTICE[6:]),
        NOTICE,
        ("", "1150230", "90000", *NOTICE[3:7], "20261205", ""),
    )
    obs = occurrence()
    with open_db(db.writer) as writer, open_db(db.reader, autocommit=True) as reader:
        reader.read_only = True
        wt, rt = db.target(db.writer), db.target(db.reader)
        assert reconcile_disclosure(reader, rt, first, obs) is None
        initial = import_disclosure(writer, wt, first, obs)
        assert (
            initial.status == "IMPORTED" and initial.bytes == len(first.raw) and initial.rows == 4
        )
        assert initial.observation_type == "disclosure" and initial.dataset == DATASET
        assert initial.observed_at == datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        assert initial.ingest_at.tzinfo is not None and initial.ingest_at != initial.observed_at
        expected = replace(initial, status="ALREADY_PRESENT")
        assert reconcile_disclosure(reader, rt, first, obs) == expected
        assert import_disclosure(writer, wt, first, obs) == expected
        actual = reader.execute(
            """
            SELECT raw, digest, row_count, source_locator, observation_ref, acquisition_verified,
                   rights_state, observed_at, ingest_at
            FROM pitlab.disclosure_observation JOIN pitlab.source_artifact USING (digest)
            WHERE occurrence_id=%s
        """,
            (obs.occurrence_id,),
        ).fetchone()
        assert actual == (
            first.raw,
            first.digest,
            4,
            obs.source_locator,
            obs.observation_ref,
            True,
            "SYNTHETIC_FIXTURE",
            initial.observed_at,
            initial.ingest_at,
        )
        record = reader.execute(
            """
            SELECT ordinal, first_line, last_line, raw_fields, report_date, reported_date,
                   reported_time, event_date, report_date_status, reported_date_status,
                   reported_time_status, event_date_status
            FROM pitlab.disclosure_row WHERE occurrence_id=%s ORDER BY ordinal
        """,
            (obs.occurrence_id,),
        ).fetchall()
        assert [row[:4] for row in record] == [
            (i + 1, 2 + 3 * i, 4 + 3 * i, list(first.rows[i].fields))
            if i < 3
            else (4, 11, 11, list(first.rows[i].fields))
            for i in range(4)
        ]
        assert record[0][4:] == (
            date(2026, 12, 5),
            date(2026, 12, 4),
            time(9, 1, 2),
            date(2027, 1, 4),
            *("INTERPRETED",) * 4,
        )
        assert record[3][4:] == (
            None,
            None,
            None,
            None,
            "MISSING",
            "INVALID",
            "UNRESOLVED",
            "UNRESOLVED",
        )
        columns = reader.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema='pitlab' AND table_name IN ('disclosure_observation','disclosure_row')
        """).fetchall()
        assert not {c[0] for c in columns} & {
            "available_at",
            "publication_at",
            "qualification",
            "supersedes",
            "event_id",
            "version_id",
        }


def test_disclosure_conflicts_and_content_reuse(disclosure_pg, open_db, monkeypatch):
    db = disclosure_pg
    real_like = replace(
        occurrence(),
        source_scope="TWSE_REPORTED",
        source_locator=SOURCE,
        observed_at=None,
        rights_ref="synthetic test license reference",
    )
    first = snapshot(NOTICE)
    changed = snapshot((*NOTICE[:5], " changed ", *NOTICE[6:]))
    with open_db(db.writer) as writer, open_db(db.reader, autocommit=True) as reader:
        wt = db.target(db.writer)
        original = import_disclosure(writer, wt, first, real_like)
        assert original.observed_at is None and original.rights_state == "LICENSE_EVIDENCE_RECORDED"
        before = inventory(reader, (*DISCLOSURES, "source_artifact"))
        for mismatch in (
            replace(real_like, observation_ref="other"),
            replace(real_like, rights_ref="other"),
            replace(real_like, acquisition_verified=False),
            replace(real_like, observed_at=occurrence().observed_at),
        ):
            with pytest.raises(DataError, match="DISCLOSURE_OCCURRENCE_CONFLICT"):
                import_disclosure(writer, wt, first, mismatch)
        with pytest.raises(DataError, match="DISCLOSURE_OCCURRENCE_CONFLICT"):
            import_disclosure(writer, wt, changed, real_like)
        with monkeypatch.context() as patch:
            patch.setattr(postgres_disclosure, "PARSER_VERSION", "test-next-parser")
            with pytest.raises(DataError, match="DISCLOSURE_OCCURRENCE_CONFLICT"):
                reconcile_disclosure(reader, db.target(db.reader), first, real_like)
        assert inventory(reader, (*DISCLOSURES, "source_artifact")) == before
        shared = replace(real_like, occurrence_id=uuid4())
        different = replace(real_like, occurrence_id=uuid4())
        assert (
            import_disclosure(writer, wt, first, shared).artifact_digest == original.artifact_digest
        )
        assert import_disclosure(writer, wt, changed, different).artifact_digest == changed.digest
        assert reconcile_disclosure(reader, db.target(db.reader), first, real_like) == replace(
            original, status="ALREADY_PRESENT"
        )
        assert (
            reader.execute(
                "SELECT count(*) FROM pitlab.disclosure_observation WHERE digest=%s",
                (first.digest,),
            ).fetchone()[0]
            >= 2
        )
        assert reader.execute(
            "SELECT count(*) FROM pitlab.source_artifact WHERE digest=%s", (changed.digest,)
        ).fetchone() == (1,)


def test_disclosure_empty_grants_and_referential_integrity(disclosure_pg, open_db):
    db = disclosure_pg
    empty = snapshot()
    obs = occurrence()
    with (
        open_db(db.writer, autocommit=True) as writer,
        open_db(db.reader, autocommit=True) as reader,
        open_db(db.admin, autocommit=True) as admin,
    ):
        wt = db.target(db.writer)
        with pytest.raises(DataError, match="EMPTY_REQUIRES_VERIFIED_ACQUISITION"):
            import_disclosure(writer, wt, empty, replace(obs, acquisition_verified=False))
        with pytest.raises(DataError, match="OBSERVATION_REQUIRES_AWARE_TIME_AND_REFERENCE"):
            import_disclosure(writer, wt, empty, replace(obs, observation_ref=None))
        with pytest.raises(DataError, match="POSTGRES_42501"):
            import_disclosure(reader, db.target(db.reader), empty, obs)
        assert import_disclosure(writer, wt, empty, obs).rows == 0
        assert reconcile_disclosure(reader, db.target(db.reader), empty, obs).rows == 0
        assert reader.execute(
            "SELECT count(*) FROM pitlab.disclosure_row WHERE occurrence_id=%s",
            (obs.occurrence_id,),
        ).fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("UPDATE pitlab.disclosure_observation SET row_count=1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute("DELETE FROM pitlab.disclosure_row")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            admin.execute(
                "UPDATE pitlab.disclosure_observation SET digest=%s WHERE occurrence_id=%s",
                ("f" * 64, obs.occurrence_id),
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            admin.execute(
                """
                INSERT INTO pitlab.disclosure_row (
                    occurrence_id,ordinal,first_line,last_line,raw_fields,report_date_status,
                    reported_date_status,reported_time_status,event_date_status
                ) VALUES (%s,1,2,2,%s,'MISSING','MISSING','MISSING','MISSING')
            """,
                (uuid4(), [""] * 9),
            )


def test_disclosure_rollback_and_recovery(disclosure_pg, open_db):
    db = disclosure_pg
    snap = snapshot(NOTICE, NOTICE)
    obs = occurrence()
    with (
        open_db(db.admin, autocommit=True) as admin,
        open_db(db.writer) as writer,
        open_db(db.reader, autocommit=True) as reader,
    ):
        before = inventory(reader, ("source_artifact", *DISCLOSURES))
        admin.execute("""
            CREATE FUNCTION pitlab.test_fail_disclosure() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.ordinal = 2 THEN RAISE EXCEPTION 'synthetic write failure'; END IF;
            RETURN NEW; END $$;
            CREATE TRIGGER test_fail_disclosure BEFORE INSERT ON pitlab.disclosure_row
            FOR EACH ROW EXECUTE FUNCTION pitlab.test_fail_disclosure();
        """)
        try:
            with pytest.raises(DataError, match="POSTGRES_P0001"):
                import_disclosure(writer, db.target(db.writer), snap, obs)
            assert inventory(reader, ("source_artifact", *DISCLOSURES)) == before
        finally:
            admin.execute("""
                DROP TRIGGER test_fail_disclosure ON pitlab.disclosure_row;
                DROP FUNCTION pitlab.test_fail_disclosure()
            """)
        assert import_disclosure(writer, db.target(db.writer), snap, obs).rows == 2
        try:
            admin.execute(
                """
                UPDATE pitlab.disclosure_row SET raw_fields[6]='tampered synthetic value'
                WHERE occurrence_id=%s AND ordinal=1
            """,
                (obs.occurrence_id,),
            )
            with pytest.raises(DataError, match="DISCLOSURE_ROW_LOCATOR_OR_CONTENT_CONFLICT"):
                reconcile_disclosure(reader, db.target(db.reader), snap, obs)
        finally:
            admin.execute(
                """
                UPDATE pitlab.disclosure_row SET raw_fields[6]=%s
                WHERE occurrence_id=%s AND ordinal=1
            """,
                (NOTICE[5], obs.occurrence_id),
            )
        assert reconcile_disclosure(reader, db.target(db.reader), snap, obs).rows == 2


@pytest.mark.parametrize("conflict", [False, True])
def test_disclosure_concurrent_occurrence(disclosure_pg, open_db, conflict):
    db = disclosure_pg
    obs = occurrence()
    first = snapshot((*NOTICE[:5], f"synthetic concurrency {obs.occurrence_id}", *NOTICE[6:]))
    second = snapshot(NOTICE, *([NOTICE] * 4)) if conflict else first
    barrier = Barrier(2)

    def run(snap):
        with open_db(db.writer) as writer:
            barrier.wait(timeout=10)
            try:
                result = import_disclosure(writer, db.target(db.writer), snap, obs)
            except DataError as error:
                return str(error), snap
            return result.status, snap

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [pool.submit(run, snap) for snap in (first, second)]
        result = [item.result(timeout=20) for item in outcomes]
    assert {status for status, _ in result} == {
        "IMPORTED",
        "DISCLOSURE_OCCURRENCE_CONFLICT" if conflict else "ALREADY_PRESENT",
    }
    committed = next(snap for status, snap in result if status == "IMPORTED")
    with open_db(db.reader) as reader:
        assert reconcile_disclosure(reader, db.target(db.reader), committed, obs).rows == len(
            committed.rows
        )
        if conflict:
            lost = next(snap for status, snap in result if status != "IMPORTED")
            assert reader.execute(
                "SELECT count(*) FROM pitlab.source_artifact WHERE digest=%s", (lost.digest,)
            ).fetchone() == (0,)


@pytest.mark.parametrize("committed", [False, True])
def test_disclosure_acknowledgement_loss(disclosure_pg, open_db, committed):
    db = disclosure_pg
    obs = occurrence()
    snap = snapshot(NOTICE, NOTICE)
    with open_db(db.reader, autocommit=True) as observer:

        class InterruptedConnection(psycopg.Connection):
            @contextmanager
            def transaction(self, *args, **kwargs):
                with super().transaction(*args, **kwargs) as transaction:
                    yield transaction
                    assert reconcile_disclosure(observer, db.target(db.reader), snap, obs) is None
                    if not committed:
                        raise psycopg.OperationalError("synthetic loss before commit")
                raise psycopg.OperationalError("synthetic loss after actual commit")

        with open_db(db.writer, connection_type=InterruptedConnection) as interrupted:
            with pytest.raises(DataError, match="CONNECTION_OUTCOME_UNKNOWN"):
                import_disclosure(interrupted, db.target(db.writer), snap, obs)
        existing = reconcile_disclosure(observer, db.target(db.reader), snap, obs)
        assert (existing is not None) == committed
    with open_db(db.writer) as writer:
        retried = import_disclosure(writer, db.target(db.writer), snap, obs)
        assert retried.status == ("ALREADY_PRESENT" if committed else "IMPORTED")
        if committed:
            assert retried == existing


def test_disclosure_backup_restore(disclosure_pg, open_db, tools_env, tmp_path):
    db = disclosure_pg
    snap = snapshot(NOTICE, NOTICE)
    obs = occurrence()
    od = parse_snapshot("OD-02", (FIXTURES / "od02-revenue.csv").read_bytes())
    # The same literal UUID can exist in both explicitly typed namespaces.
    measurement = Occurrence(obs.occurrence_id, "SYNTHETIC", "namespace-probe.csv")
    with open_db(db.writer) as writer:
        assert import_disclosure(writer, db.target(db.writer), snap, obs).status == "IMPORTED"
        assert import_snapshot(writer, db.target(db.writer), od, measurement).status == "IMPORTED"
    with open_db(db.restore, autocommit=True) as admin:
        assert admin.execute("""
            SELECT current_database(),current_user,current_setting('port')::int,
                   shobj_description(oid,'pg_database'),to_regnamespace('pitlab')
            FROM pg_database WHERE datname=current_database()
        """).fetchone() == (
            db.restore["dbname"],
            db.restore["user"],
            db.port,
            DISPOSABLE_DATABASE,
            None,
        )
        with admin.cursor() as cursor:
            postgres._require_fresh(cursor)
    tool_root = os.environ.get("PITLAB_TEST_PG_BIN")
    dump_tool, restore_tool = (
        str(Path(tool_root) / name) if tool_root else name for name in ("pg_dump", "pg_restore")
    )
    backup = tmp_path / "disclosure-synthetic.dump"
    with backup.open("wb") as output:
        dumped = subprocess.run(
            [dump_tool, "--format=custom", "--no-password", "--dbname", db.admin["dbname"]],
            env=tools_env(),
            stdout=output,
            stderr=subprocess.PIPE,
            timeout=60,
        )
    assert dumped.returncode == 0 and backup.read_bytes().startswith(b"PGDMP")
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
                db.restore["dbname"],
            ],
            env=tools_env(),
            stdin=source,
            capture_output=True,
            timeout=60,
        )
    assert restored.returncode == 0, "native disclosure pg_restore failed"
    with open_db(db.restore) as admin:
        db.grant_access(admin)
        grants(admin, db)
    restored_reader = db.restored(db.reader)
    with (
        open_db(db.reader, autocommit=True) as original,
        open_db(restored_reader, autocommit=True) as separate,
    ):
        tables = ("schema_version", *MEASUREMENTS, *DISCLOSURES)
        assert inventory(original, tables) == inventory(separate, tables)
        assert schema_revision(separate, db.target(restored_reader)) == 2
        assert reconcile_disclosure(separate, db.target(restored_reader), snap, obs).rows == 2
        assert reconcile_snapshot(separate, db.target(restored_reader), od, measurement).rows == 3
