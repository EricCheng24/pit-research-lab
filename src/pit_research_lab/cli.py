"""Minimal command-line interface for the installed package."""

import argparse
from importlib.metadata import version
from pathlib import Path


def main() -> None:
    """Display help or the installed distribution version."""
    parser = argparse.ArgumentParser(description="PIT Research Lab package information.")
    parser.add_argument("--version", action="version", version=version("pit-research-lab"))
    commands = parser.add_subparsers(dest="command")
    synthetic = commands.add_parser("synthetic", help="run the synthetic research example")
    synthetic.add_argument("--output-dir", type=Path, required=True)
    from pit_research_lab.data.acquisition_cli import configure as configure_acquisition
    from pit_research_lab.data.cli import configure

    data = commands.add_parser("data", help="parse and store unqualified reported snapshots")
    configure(data)
    acquisition = commands.add_parser("acquire", help="acquire and inspect private source captures")
    configure_acquisition(acquisition)
    args = parser.parse_args()
    if args.command == "synthetic":
        from pit_research_lab.research.example import run_example

        run_example(args.output_dir)
    elif args.command == "data":
        from pit_research_lab.data.cli import main as data_main

        data_main(args, data)
    elif args.command == "acquire":
        from pit_research_lab.data.acquisition_cli import main as acquisition_main

        acquisition_main(args, acquisition)
