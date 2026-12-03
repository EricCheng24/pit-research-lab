"""The in-memory handoff must establish forecast correctness before price access."""

from dataclasses import replace

import pytest

from pit_research_lab.environment.decisions import F5Error
from pit_research_lab.evaluation import policy_inputs, prices
from pit_research_lab.evaluation.policy_comparison import compare_weekly_policies, prepare
from pit_research_lab.evaluation.walk_forward import run_walk_forward
from pit_research_lab.mvp.research_vslice.contracts import research_bytes
from pit_research_lab.research.panel import digest, load_synthetic_panel


@pytest.fixture(scope="module")
def research():
    panel = load_synthetic_panel()
    return panel, run_walk_forward(panel)


def changed_result(result, body):
    return replace(result, content_id=digest(body), _content=research_bytes(body))


def test_invalid_typed_handoff_refuses_before_prices(research, monkeypatch):
    panel, result = research

    def forbidden():
        pytest.fail("prices opened before handoff validation")

    monkeypatch.setattr(prices, "pinned_body", forbidden)
    monkeypatch.setattr(policy_inputs.f2, "load_synthetic_panel", lambda: panel)
    with pytest.raises(F5Error, match="F3_PROTOCOL_DATASET"):
        compare_weekly_policies(
            replace(result, protocol=replace(result.protocol, horizon_sessions=21)), panel
        )
    with pytest.raises(F5Error, match="F3_PROTOCOL_DATASET"):
        compare_weekly_policies(replace(result, dataset_digest="0" * 64), panel)
    body = result.payload()
    assert type(body["bindings"][0]["tick"]) is int and body["bindings"][0]["tick"] == 0
    body["bindings"][0]["tick"] = False
    with pytest.raises(F5Error, match="HISTORICAL_BINDING_GRID"):
        compare_weekly_policies(changed_result(result, body), panel)
    body = result.payload()
    body["predictions"][0]["rows"][0]["issuer"] = "FOREIGN"
    with pytest.raises(F5Error, match="PREDICTION_SEMANTICS"):
        compare_weekly_policies(changed_result(result, body), panel)
    body = result.payload()
    body["training"][0]["members"][0]["target"]["available_at"] = "2026-01-01T18:00:00+08:00"
    with pytest.raises(F5Error, match="TRAINING_MEMBERSHIP_MISMATCH"):
        compare_weekly_policies(changed_result(result, body), panel)


def test_audit_and_scored_outcomes_are_outside_forecast_validation(research, monkeypatch):
    panel, result = research
    monkeypatch.setattr(policy_inputs.f2, "load_synthetic_panel", lambda: panel)
    original = policy_inputs.validate_research_result(result, panel)
    body = result.payload()
    body["targets"] = [{"unavailable_at_decision": "cannot reach the policy"}]
    body["aggregate"] = {"audit": "also outside the observation"}
    changed = policy_inputs.validate_research_result(changed_result(result, body), panel)
    assert changed == original
    assert prepare(changed, panel.cutoffs).payload() == prepare(original, panel.cutoffs).payload()
