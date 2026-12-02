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
    args = parser.parse_args()
    if args.command == "synthetic":
        from pit_research_lab.research.example import run_example

        run_example(args.output_dir)
