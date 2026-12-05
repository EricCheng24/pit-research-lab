"""Command-line access to local TWSE-shaped snapshots and explicit PostgreSQL targets."""

import argparse
import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

import psycopg

from .disclosure import DATASET, DisclosureSnapshot, parse_disclosure
from .postgres import (
    DISPOSABLE_DATABASE,
    RESEARCH_DATABASE,
    DataError,
    ImportResult,
    Occurrence,
    Target,
    import_snapshot,
    migrate,
    reconcile_snapshot,
    schema_revision,
)
from .postgres_disclosure import (
    DisclosureOccurrence,
    DisclosureResult,
    import_disclosure,
    reconcile_disclosure,
)
from .twse import LIMIT, SnapshotError, parse_snapshot


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="data_action", required=True)
    for name in ("parse", "migrate", "schema-version", "import", "reconcile"):
        command = actions.add_parser(name)
        if name in {"parse", "import", "reconcile"}:
            command.add_argument("profile", choices=("OD-01", "OD-02", DATASET))
            command.add_argument("csv", type=Path)
        if name == "migrate":
            command.add_argument("--revision", choices=(1, 2), type=int)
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
            command.add_argument("--rights-ref", help="reference to TWSE-18415 license evidence")
            command.add_argument(
                "--acquisition-verified",
                action="store_true",
                help="attest that the referenced TWSE-18415 acquisition was complete",
            )


def run(args: argparse.Namespace) -> None:
    action = args.data_action
    if action in {"migrate", "schema-version"}:
        snapshot = None
    else:
        with args.csv.open("rb") as source:
            raw = source.read(LIMIT + 1)
        snapshot = (
            parse_disclosure(raw) if args.profile == DATASET else parse_snapshot(args.profile, raw)
        )
    if action == "parse":
        assert snapshot is not None
        print(
            json.dumps(
                {
                    "profile": DATASET
                    if isinstance(snapshot, DisclosureSnapshot)
                    else snapshot.profile,
                    "sha256": snapshot.digest,
                    "rows": len(snapshot.rows),
                }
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
            print(migrate(connection, target, revision=args.revision))
            return
        if action == "schema-version":
            print(schema_revision(connection, target))
            return
        assert snapshot is not None
        provenance = (
            args.occurrence,
            args.scope,
            args.source,
            args.observed_at,
            args.observation_ref,
        )
        result: DisclosureResult | ImportResult | None
        if isinstance(snapshot, DisclosureSnapshot):
            disclosure = DisclosureOccurrence(
                *provenance,
                acquisition_verified=args.acquisition_verified,
                rights_ref=args.rights_ref,
            )
            disclosure_operation = (
                reconcile_disclosure if action == "reconcile" else import_disclosure
            )
            result = disclosure_operation(connection, target, snapshot, disclosure)
        else:
            if args.rights_ref is not None or args.acquisition_verified:
                raise DataError("DISCLOSURE_OPTIONS_REQUIRE_TWSE_18415")
            operation = reconcile_snapshot if action == "reconcile" else import_snapshot
            result = operation(connection, target, snapshot, Occurrence(*provenance))
        print(json.dumps({"status": "ABSENT"} if result is None else asdict(result), default=str))


def main(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    try:
        run(args)
    except (SnapshotError, DataError) as error:
        parser.exit(2, f"{error}\n")
    except (psycopg.Error, OSError):
        parser.exit(2, "DATABASE_OR_FILE_ACCESS_FAILED\n")
