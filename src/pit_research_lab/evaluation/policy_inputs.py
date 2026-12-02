"""Reconstruct admissible forecasts and project one shared decision observation."""

import time
from typing import Any

from pit_research_lab.environment.decisions import (
    CALENDAR_SHA,
    FIT_TIMES,
    ISSUERS,
    DecisionFact,
    DecisionForecast,
    DecisionObservation,
    IssuerInput,
    require,
)
from pit_research_lab.evaluation import walk_forward as f3
from pit_research_lab.evaluation.walk_forward_contracts import (
    FOLDS,
    LIMITATIONS,
    Protocol,
    fraction_read,
)
from pit_research_lab.mvp.research_vslice.contracts import research_bytes
from pit_research_lab.research import panel as f2


def fact(value: f2.RevenueFact, cutoff: str) -> DecisionFact:
    public = value.available_at is not None and f2.instant(value.available_at) < f2.instant(cutoff)
    return DecisionFact(
        value.month,
        value.state,
        value.amount,
        value.unit,
        value.basis,
        value.source_ref if public else None,
        value.version_ref if public else None,
        value.publication if public else None,
        value.available_at if public else None,
        value.native_state,
        value.reason,
        value.qualification_ref,
    )


def project(
    observation: f2.PanelObservation, row: dict[str, Any], state: dict[str, Any]
) -> IssuerInput:
    o = f2.verify_observation(observation)
    require(
        state["dataset_digest"] == o.dataset_digest
        and state["protocol_ref"] == Protocol().identity,
        "FORECAST_STATE_DATASET_PROTOCOL",
    )
    f2.closed(row, "sample_id issuer tick decision_time binding_id state value reason")
    require(
        (row["sample_id"], row["issuer"], row["tick"], row["decision_time"], row["binding_id"])
        == (o.sample_id, o.issuer, o.tick, o.cutoff, o.binding_id),
        "FORECAST_BINDING",
    )
    value = fraction_read(row["value"]) if row["value"] is not None else None
    forecast = DecisionForecast(
        o.sample_id,
        o.issuer,
        o.tick,
        o.cutoff,
        o.dataset_digest,
        CALENDAR_SHA,
        o.binding_id,
        state["fold"],
        state["fit_cutoff"],
        state["protocol_ref"],
        state["state_id"],
        "OLS_INTERCEPT_ONE_REGRESSOR_V1",
        20,
        row["state"],
        value,
        row["reason"],
    )
    forecast.validate()
    reason = next(
        ("INFORMATION_" + x.state for x in (o.current, o.previous) if x.state != "KNOWN"), "NONE"
    )
    return IssuerInput(
        o.issuer,
        o.sample_id,
        o.binding_id,
        fact(o.current, o.cutoff),
        fact(o.previous, o.cutoff),
        f3.growth(o) if reason == "NONE" else None,
        "KNOWN" if reason == "NONE" else "UNAVAILABLE",
        reason,
        forecast,
        reason == "NONE",
        reason,
    )


def _reconstruct_forecasts(
    values: dict[str, Any], panel: f2.ResearchPanel
) -> tuple[tuple[DecisionObservation, ...], list[dict[str, Any]]]:
    """Trusted kernel reconstruction; prior mature labels only, never OOS scoring."""
    started = time.monotonic()
    protocol = Protocol()
    spec = values["spec"]
    require(
        research_bytes(spec["protocol"]) == research_bytes(protocol.payload())
        and spec["protocol_ref"] == protocol.identity
        and spec["dataset_digest"] == panel.dataset_digest,
        "F3_PROTOCOL_DATASET",
    )
    expected_bindings = [panel.observation(i, t).public() for t in range(96) for i in ISSUERS]
    require(
        research_bytes(values["bindings"]["observations"]) == research_bytes(expected_bindings)
        and len(expected_bindings) == 480,
        "HISTORICAL_BINDING_GRID",
    )
    require(
        research_bytes(values["bindings"]["qualification_receipts"])
        == research_bytes(panel.qualification_receipts()),
        "QUALIFICATION_RECEIPTS",
    )
    require(
        len(values["states"]["states"])
        == len(values["predictions"]["batches"])
        == len(values["folds"]["training"])
        == 2,
        "FOLD_GRID",
    )
    output, handoff = [], []
    for index, fold in enumerate(FOLDS):
        require(time.monotonic() - started <= 600, "VERIFICATION_BUDGET")
        training = f3.training_set(panel, fold, protocol)
        require(training.fit_cutoff == FIT_TIMES[index], "FIT_CUTOFF_MISMATCH")
        require(
            research_bytes(values["folds"]["training"][index])
            == research_bytes(
                {"training_ref": f2.digest(training.payload()), **training.payload()}
            ),
            "TRAINING_MEMBERSHIP_MISMATCH",
        )
        # Existing exact F3 kernel, no tuning/new framework or OOS-label capability.
        state = f3.fit(training, protocol)
        state_payload = {"state_id": state.state_id, **state.payload()}
        require(
            research_bytes(values["states"]["states"][index]) == research_bytes(state_payload),
            "FITTED_STATE_MISMATCH",
        )
        observations = tuple(
            panel.observation(i, t) for t in range(fold.test_start, fold.test_end) for i in ISSUERS
        )
        batch = f3.predict(state, observations, protocol)
        require(
            research_bytes(values["predictions"]["batches"][index])
            == research_bytes({"prediction_id": batch.prediction_id, **batch.payload()}),
            "PREDICTION_SEMANTICS",
        )
        for tick in range(fold.test_start, fold.test_end):
            rows = [r for r in batch.rows if r.tick == tick]
            cells = tuple(
                project(panel.observation(r.issuer, tick), r.payload(), state_payload) for r in rows
            )
            obs = DecisionObservation(
                tick, panel.cutoffs[tick], CALENDAR_SHA, panel.dataset_digest, cells
            )
            obs.validate(production=True)
            output.append(obs)
        for row in batch.rows:
            handoff.append(
                {
                    **row.payload(),
                    "horizon": "20_SUBSEQUENT_SESSIONS",
                    "meaning": "UNADJUSTED_SIMPLE_RETURN_FORECAST_NOT_ACTION",
                    "method": "OLS_INTERCEPT_ONE_REGRESSOR_V1",
                    "fold": fold.name,
                    "fit_cutoff": training.fit_cutoff,
                    "state_id": state.state_id,
                    "dataset_digest": panel.dataset_digest,
                    "protocol_ref": protocol.identity,
                    "research_result_ref": values["result_ref"],
                    "limitations": list(LIMITATIONS),
                    "eligibility": "AUTHORED_SYNTHETIC_LOCAL_RELEASE_NO_APP_ADMISSION",
                }
            )
    return tuple(output), handoff


def verify_semantics(
    values: dict[str, Any], panel: f2.ResearchPanel
) -> tuple[DecisionObservation, ...]:
    observations, handoff = _reconstruct_forecasts(values, panel)
    require(
        research_bytes(values["handoff"]["rows"]) == research_bytes(handoff)
        and len(handoff) == 240,
        "HANDOFF_SEMANTICS",
    )
    return observations


def validate_research_result(
    result: f3.WalkForwardResult, panel: f2.ResearchPanel
) -> tuple[DecisionObservation, ...]:
    """Reconstruct the only fields permitted to influence decisions.

    Validate against a fresh source-backed panel. Scored outcomes and run metadata
    are outside this validation scope and never enter the decision projection.
    """
    require(type(result) is f3.WalkForwardResult, "RESEARCH_RESULT_TYPE")
    require(type(panel) is f2.ResearchPanel, "RESEARCH_PANEL_TYPE")
    trusted = f2.load_synthetic_panel()
    require(
        (panel.dataset_digest, panel.cutoffs, panel.issuers, panel.calendar_id)
        == (trusted.dataset_digest, trusted.cutoffs, trusted.issuers, trusted.calendar_id),
        "RESEARCH_PANEL_CONTEXT",
    )
    require(
        type(result.protocol) is Protocol
        and research_bytes(result.protocol.payload()) == research_bytes(Protocol().payload())
        and result.dataset_digest == trusted.dataset_digest,
        "F3_PROTOCOL_DATASET",
    )
    execution = result.payload()
    require(
        all(
            type(execution[key]) is list
            for key in (
                "bindings",
                "training",
                "states",
                "predictions",
            )
        )
        and type(execution["qualification_receipts"]) is dict,
        "RESEARCH_FORECAST_SHAPE",
    )
    values = {
        "spec": {
            "protocol": result.protocol.payload(),
            "protocol_ref": result.protocol.identity,
            "dataset_digest": result.dataset_digest,
        },
        "bindings": {
            "observations": execution["bindings"],
            "qualification_receipts": execution["qualification_receipts"],
        },
        "folds": {"training": execution["training"]},
        "states": {"states": execution["states"]},
        "predictions": {"batches": execution["predictions"]},
        "result_ref": result.content_id,
    }
    observations, handoff = _reconstruct_forecasts(values, trusted)
    require(len(observations) == 48 and len(handoff) == 240, "HANDOFF_SEMANTICS")
    return observations
