"""Packaged kernel entry points retain causal request binding without Git."""

from dataclasses import replace

from b03_inputs import causal_request

from pit_research_lab.domain.causal_derivation import B03Result
from pit_research_lab.domain.contracts import BlockingFailure
from pit_research_lab.pit.evaluation import evaluate_causal, observe_causal_implementation


def test_package_causal_call_retains_bound_context():
    code = observe_causal_implementation()
    request = causal_request(code, missing=True)
    assert isinstance(evaluate_causal(request), B03Result)
    wrong_code = replace(code, profile_ref="foreign-profile")
    invalid = replace(request, retained=replace(request.retained, code=wrong_code))
    assert isinstance(evaluate_causal(invalid), BlockingFailure)
