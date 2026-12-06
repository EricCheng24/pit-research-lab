"""Operator CLI for Native acquisition and file custody."""

import argparse
import json
from uuid import UUID

from .acquisition import AcquisitionError, acquire, profile_info, saved
from .acquisition_sources import SOURCES


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="acquisition_action", required=True)
    actions.add_parser("profiles", help="list fixed source profiles and policy")
    fetch = actions.add_parser("fetch", help="show or make a single source request")
    fetch.add_argument("--source", required=True, choices=SOURCES)
    mode = fetch.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    fetch.add_argument("--store", default="native", help="private workspace store name")
    for name in ("inspect", "revalidate"):
        action = actions.add_parser(name)
        action.add_argument("attempt", type=UUID)
        action.add_argument("--store", default="native")


def main(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    try:
        action = args.acquisition_action
        if action == "profiles":
            print(
                json.dumps(
                    [profile_info(source) for source in SOURCES.values()], ensure_ascii=False
                )
            )
            return
        if action == "fetch":
            source = SOURCES[args.source]
            if not args.live:
                print(
                    json.dumps(
                        {**profile_info(source), "state": "DRY_RUN", "request_state": "NOT_SENT"},
                        ensure_ascii=False,
                    )
                )
                return
            result = acquire(source, args.store)
        else:
            result = saved(args.store, args.attempt, revalidate=action == "revalidate")
    except (AcquisitionError, OSError, ValueError) as error:
        reason = str(error) if isinstance(error, AcquisitionError) else "CUSTODY_OR_RECEIPT_FAILED"
        print(
            json.dumps(
                {"state": "OPERATION_FAILED", "reason": reason, "import_eligible": False},
                ensure_ascii=False,
            )
        )
        parser.exit(2)
    print(json.dumps(result, ensure_ascii=False))
    if result["state"] not in {"VALIDATED", "VALID_EMPTY", "CAPTURE_PRESERVED"}:
        parser.exit(2)
