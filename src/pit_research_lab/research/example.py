"""Run the packaged synthetic PIT, walk-forward and policy example."""

import argparse
import json
import platform
import subprocess
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from pit_research_lab.environment.decisions import F5Error, wire
from pit_research_lab.evaluation.policy_comparison import compare_weekly_policies
from pit_research_lab.evaluation.walk_forward import run_walk_forward
from pit_research_lab.evaluation.walk_forward_contracts import decimal_text

from .panel import MANIFEST_SHA256, SOURCE_SHA256, PanelError, load_synthetic_panel, require


def runtime_provenance() -> dict[str, str | None]:
    root = Path(__file__).resolve().parents[3]
    revision = None
    state = "UNKNOWN"
    if (root / ".git").exists():
        try:
            command = ["git", "--no-optional-locks", "-C", str(root)]
            revision = subprocess.check_output(
                [*command, "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL, timeout=3
            ).strip()
            changes = subprocess.check_output(
                [*command, "status", "--porcelain", "--untracked-files=all"],
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            state = "DEVELOPMENTAL_DIRTY" if changes else "CLEAN_CHECKOUT"
        except (OSError, subprocess.SubprocessError):
            state = "UNKNOWN"
    return {
        "git_commit": revision,
        "worktree": state,
        "package": version("pit-research-lab"),
        "runtime": platform.python_implementation() + " " + platform.python_version(),
        "source_sha256": SOURCE_SHA256,
        "manifest_sha256": MANIFEST_SHA256,
        "formal_reproducibility": "NOT_ATTESTED",
    }


def run_example(output: Path) -> None:
    """Produce a new private report directory containing only synthetic outputs."""
    require(
        output.is_absolute()
        and ".." not in output.parts
        and not any(path.is_symlink() for path in (output, *output.parents)),
        "UNSAFE_OUTPUT_PATH",
    )
    root = Path(__file__).resolve().parents[3]
    require(not ((root / ".git").exists() and output.is_relative_to(root)), "OUTPUT_IN_CHECKOUT")
    output.mkdir(mode=0o700)
    provenance = runtime_provenance()
    panel = load_synthetic_panel()
    selections = [
        {
            "cutoff": cutoff,
            **asdict(panel.select_revenue("SYN-L1-2", "2024-04", cutoff)),
        }
        for cutoff in ("2024-05-17T18:00:00+08:00", "2024-05-17T18:00:01+08:00")
    ]
    research = run_walk_forward(panel)
    comparison = compare_weekly_policies(research, panel)
    content = {
        "schema": "PITLAB_SYNTHETIC_RESEARCH_EXAMPLE_V1",
        "dataset_digest": research.dataset_digest,
        "protocol": research.protocol.payload(),
        "research_content_id": research.content_id,
        "pit_selection": selections,
        "walk_forward": research.payload(),
        "policy_comparison": {
            "provenance": comparison.provenance,
            "observations": [wire(observation) for observation in comparison.observations],
            "sealed": comparison.decisions.payload(),
            "ledger": comparison.ledger,
        },
    }
    for name, value in (("scientific.json", content), ("provenance.json", provenance)):
        (output / name).write_text(json.dumps(wire(value), sort_keys=True, allow_nan=False) + "\n")
    for selected in selections:
        print(selected["cutoff"], selected["source_ref"], selected["amount"])
    for fold in research.folds:
        print(fold["fold"], "trained", fold["training_count"], "scored", len(fold["scored_ids"]))
    for decision in comparison.decisions.slots[:3]:
        action = decision.policy_action
        print(
            "tick",
            decision.tick,
            decision.policy_id,
            decision.outcome,
            wire(action) if action is not None else decision.failure_cause,
        )
    for policy, book in comparison.ledger["books"].items():
        metrics = book["candidate_metrics"]
        print(
            policy,
            "net",
            decimal_text(metrics["net_return"]),
            "gross",
            decimal_text(metrics["linked_pre_friction_gross_return"]),
            "fee",
            decimal_text(book["total_fee"]),
            "slippage",
            decimal_text(book["total_slippage"]),
        )
    print(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        run_example(args.output_dir)
    except (F5Error, PanelError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
