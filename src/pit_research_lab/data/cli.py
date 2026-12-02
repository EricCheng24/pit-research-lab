"""Command-line access to local TWSE-shaped snapshots and explicit PostgreSQL targets."""

import argparse
import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

import psycopg

from .postgres import (
    DISPOSABLE_DATABASE,
    RESEARCH_DATABASE,
    DataError,
    Occurrence,
    Target,
    import_snapshot,
    migrate,
    reconcile_snapshot,
)
from .twse import LIMIT, SnapshotError, parse_snapshot


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="data_action", required=True)
    for name in ("parse", "migrate", "import", "reconcile"):
        command = actions.add_parser(name)
        if name != "migrate":
            command.add_argument("profile", choices=("OD-01", "OD-02"))
            command.add_argument("csv", type=Path)
        if name != "parse":
            command.add_argument("--database", required=True)
            command.add_argument("--role", required=True)
            command.add_argument("--server-port", required=True, type=int)
            command.add_argument("--disposable", action="store_true")
        if name in {"import", "reconcile"}:
            command.add_argument("--occurrence", required=True, type=UUID)
            command.add_argument("--scope", required=True, choices=("SYNTHETIC", "TWSE_REPORTED"))
            command.add_argument("--source", required=True)
            command.add_argument("--observed-at", type=datetime.fromisoformat)
            command.add_argument("--observation-ref")


def run(args: argparse.Namespace) -> None:
    action = args.data_action
    if action != "migrate":
        with args.csv.open("rb") as source:
            snapshot = parse_snapshot(args.profile, source.read(LIMIT + 1))
    if action == "parse":
        print(
            json.dumps(
                {"profile": snapshot.profile, "sha256": snapshot.digest, "rows": len(snapshot.rows)}
            )
        )
        return
    dsn = os.environ.get("PITLAB_DSN")
    if not dsn:
        raise DataError("PITLAB_DSN_REQUIRED")
    target = Target(
        args.database,
        args.role,
        args.server_port,
        DISPOSABLE_DATABASE if args.disposable else RESEARCH_DATABASE,
    )
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        if action == "migrate":
            print(migrate(connection, target))
            return
        occurrence = Occurrence(
            args.occurrence,
            args.scope,
            args.source,
            args.observed_at,
            args.observation_ref,
        )
        operation = reconcile_snapshot if action == "reconcile" else import_snapshot
        result = operation(connection, target, snapshot, occurrence)
        print(json.dumps({"status": "ABSENT"} if result is None else asdict(result), default=str))


def main(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    try:
        run(args)
    except (SnapshotError, DataError) as error:
        parser.exit(2, f"{error}\n")
    except (psycopg.Error, OSError):
        parser.exit(2, "DATABASE_OR_FILE_ACCESS_FAILED\n")
