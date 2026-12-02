"""Explicit loopback targets created for this run, with PostgreSQL-native roles."""

import os
import re
from dataclasses import dataclass
from secrets import token_hex

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from pit_research_lab.data.postgres import DISPOSABLE_DATABASE, Target, _require_fresh, migrate


def connect(settings, *, connection_type=psycopg.Connection, **options):
    try:
        return connection_type.connect(
            **settings, hostaddr=settings["host"], connect_timeout=5, **options
        )
    except psycopg.Error:
        pytest.fail(
            "Could not connect to the explicitly configured disposable PostgreSQL", pytrace=False
        )


@dataclass(repr=False)
class Database:
    admin: dict
    writer: dict
    reader: dict
    restore: dict
    port: int

    def target(self, settings):
        return Target(settings["dbname"], settings["user"], self.port, DISPOSABLE_DATABASE)

    def restored(self, settings):
        return settings | {"dbname": self.restore["dbname"]}

    def grant_access(self, connection):
        names = sql.SQL(", ").join(
            sql.Identifier(item["user"]) for item in (self.writer, self.reader)
        )
        connection.execute(sql.SQL("GRANT USAGE ON SCHEMA pitlab TO {}").format(names))
        connection.execute(
            sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA pitlab TO {}").format(names)
        )
        connection.execute(
            sql.SQL(
                "GRANT INSERT ON pitlab.source_artifact, pitlab.source_snapshot,"
                " pitlab.reported_version, pitlab.source_row TO {}"
            ).format(sql.Identifier(self.writer["user"]))
        )


@pytest.fixture(scope="session")
def pg():
    dsn = os.environ.get("PITLAB_TEST_DSN")
    if not dsn:
        pytest.fail(
            "PITLAB_TEST_DSN required. Use a fresh isolated loopback PostgreSQL target.",
            pytrace=False,
        )
    try:
        admin = conninfo_to_dict(dsn)
    except psycopg.Error:
        pytest.fail("Invalid disposable PostgreSQL connection settings", pytrace=False)
    dbname = admin.get("dbname", "")
    if not (
        re.fullmatch(r"pitlab_test_[a-z0-9]{1,24}", dbname)
        and admin.get("host") in {"127.0.0.1", "::1"}
        and set(admin) <= {"dbname", "host", "port", "user", "password", "sslmode"}
        and admin.get("port", "").isdigit()
        and admin.get("user")
    ):
        pytest.fail(
            "Disposable database name, explicit local host, port and login required", pytrace=False
        )
    port = int(os.environ.get("PITLAB_TEST_SERVER_PORT", admin["port"]))
    database = Database(
        admin,
        admin | {"user": dbname + "_writer", "password": token_hex(24)},
        admin | {"user": dbname + "_reader", "password": token_hex(24)},
        admin | {"dbname": dbname + "_restore"},
        port,
    )
    for settings in (database.admin, database.restore):
        with connect(settings) as connection:
            connection.execute("SET LOCAL search_path = pg_catalog, pg_temp")
            actual = connection.execute(
                """SELECT current_database(), current_user, session_user, current_setting('port')::int,
                          shobj_description(oid, 'pg_database'), to_regnamespace('pitlab')
                   FROM pg_catalog.pg_database WHERE datname = current_database()"""
            ).fetchone()
            assert actual == (
                settings["dbname"],
                settings["user"],
                settings["user"],
                port,
                DISPOSABLE_DATABASE,
                None,
            )
            with connection.cursor() as cursor:
                _require_fresh(cursor)
    with connect(database.admin) as connection:
        for settings in (database.writer, database.reader):
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(sql.Identifier(settings["user"]), sql.Literal(settings["password"]))
            )
        for settings in (database.admin, database.restore):
            name = sql.Identifier(settings["dbname"])
            connection.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(name))
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                    name,
                    sql.Identifier(database.writer["user"]),
                    sql.Identifier(database.reader["user"]),
                )
            )
    with connect(database.admin) as connection:
        assert migrate(connection, database.target(database.admin)) == "APPLIED"
    with connect(database.admin) as connection:
        database.grant_access(connection)
    return database


@pytest.fixture
def open_db():
    return connect


@pytest.fixture
def tools_env(pg):
    # Native libpq environment scoped to client children; never print it.
    tools = {key: value for key, value in pg.admin.items() if key != "dbname"}
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG") or k == "PGPASSFILE"}
    env.update({"PG" + key.upper(): value for key, value in tools.items()})
    env["PGHOSTADDR"] = pg.admin["host"]
    env["PGCONNECT_TIMEOUT"] = "5"
    return env.copy
