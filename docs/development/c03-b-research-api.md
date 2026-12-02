# Synthetic research from Python

Use the installed `pit_research_lab` package with Python 3.12. This example uses the
packaged synthetic dataset and its published fixture manifest.

```python
from pit_research_lab.research.panel import load_synthetic_panel
from pit_research_lab.evaluation.walk_forward import run_walk_forward
from pit_research_lab.evaluation.policy_comparison import compare_weekly_policies

panel = load_synthetic_panel()
for as_of in ("2024-05-17T18:00:00+08:00", "2024-05-17T18:00:01+08:00"):
    claim = panel.select_revenue("SYN-L1-2", "2024-04", as_of)
    print(as_of, claim.amount, claim.version_ref)

result = run_walk_forward(panel)
comparison = compare_weekly_policies(result, panel)
print(result.folds, result.aggregate)
for policy, book in comparison.ledger["books"].items():
    print(policy, book["candidate_metrics"], book["total_fee"], book["total_slippage"])
```

Run the complete example from a terminal using an unused output path whose
parent exists.

```sh
uv run --locked pitlab --help
uv run --locked pitlab synthetic --output-dir /tmp/pitlab-synthetic-example
```

The example writes `scientific.json` with exact numerical values, observation
and decision records, and the evaluation ledger. `provenance.json` records the
data and manifest identities, package and Python versions, and Git context
when available. The research result identifies its protocol, dataset, and
canonical content. The comparison reconstructs the forecast inputs from the
packaged synthetic source before sealing all decisions and opening the
evaluation price interface. Its validation status covers the forecast
handoff. Research scores and audit information stay outside policy inputs.
A formal reproducibility claim requires recoverable versions of code, data, and
configuration.

| Previous research import | Current import |
| --- | --- |
| `mvp.f2.research_panel.load_panel` | `research.panel.load_synthetic_panel` |
| `mvp.f3_l1.experiment` | `evaluation.walk_forward`, with `run_walk_forward` as the public entry |
| `mvp.f3_l1.contracts` | `evaluation.walk_forward_contracts` |
| `mvp.f3_l1.replay` and `mvp.f3_l1.cli` | `evaluation.research_replay` and `evaluation.research_cli` for the checkout-based walk-forward export and integrity check |
| `mvp.f5.experiment` | `evaluation.policy_comparison`, with `compare_weekly_policies` as the public entry |
| `mvp.f5.contracts` and `mvp.f5.policies` | `environment.decisions` and `environment.policies` |
| `mvp.f5.inputs`, `mvp.f5.prices`, `mvp.f5.accounting` | `evaluation.policy_inputs`, `evaluation.prices`, `evaluation.accounting` |

`pit.evaluation` exposes typed `evaluate_slice`, `evaluate_asof`,
`evaluate_derived`, `evaluate_ratio`, and `evaluate_causal`. The causal request
binds its retained implementation reference using
`observe_causal_implementation()`. The qualification algorithms and typed
request schemas in `domain` retain their existing scientific and diagnostic
formats. The historical engineering entry points in `mvp.f2` still validate their
checkout receipts. In particular, `asof_requests.observation_reason` is used
by the derived, ratio, causal, and weekly diagnostic replay adapters. Their
fixed kernel paths and checkout checks belong to the old diagnostic
evidence formats. Moving those kernels or retiring their checkout checks
requires versioning those formats and migrating the receipt comparisons,
including the offline source profiles. Direct PIT calls use the same
kernels through package-local byte observations. The four-cutoff
environment under `mvp.research_vslice` retains its existing API.

Use `mvp.f6.historical_f5` to inspect compatible historical archive fixtures.
The old F5 writer remains as a historical receipt reader and refusal path
for its original producer closure. Use the original Git revision for that
writer; the current checkout does not supply those pinned producer files.
The checkout-based walk-forward export uses `PITLAB_WALK_FORWARD_*_V1`.
The local comparison reports use a separate synthetic schema. Neither format
is an input to the historical viewer or carries an original-producer
attestation. Current persistence usage is in the [native data guide](c03-c-native-data.md).
