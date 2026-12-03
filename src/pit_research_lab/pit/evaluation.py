"""PIT qualification and selection using explicit scientific inputs."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from pit_research_lab.domain.asof_slice import AsOfRequest
from pit_research_lab.domain.asof_slice import evaluate_asof as _evaluate_asof
from pit_research_lab.domain.causal_derivation import (
    B03_CODE_PATHS,
    B03CodeObservation,
    B03Refusal,
    B03Request,
    B03Result,
)
from pit_research_lab.domain.causal_slice import evaluate_causal as _evaluate_causal
from pit_research_lab.domain.contracts import BlockingFailure, CodePin, SemanticContext
from pit_research_lab.domain.derivation import (
    S4_CODE_PATHS,
    DependencySlot,
    DerivedResult,
    FeatureSpec,
)
from pit_research_lab.domain.derived_slice import evaluate_derived as _evaluate_derived
from pit_research_lab.domain.pit_slice import CODE_PATHS, CodeObservation, SliceResult
from pit_research_lab.domain.pit_slice import evaluate_slice as _evaluate_slice
from pit_research_lab.domain.ratio import (
    RATIO_CODE_PATHS,
    RatioCodeObservation,
    RatioFeatureSpec,
    RatioResult,
)
from pit_research_lab.domain.ratio_slice import evaluate_ratio as _evaluate_ratio
from pit_research_lab.domain.selection import S3_CODE_PATHS, AsOfSelectionResult
from pit_research_lab.domain.temporal import EvidenceRequest

_PACKAGE = Path(__file__).resolve().parents[1]


def _package_pins(paths: tuple[str, ...]) -> tuple[tuple[CodePin, ...], tuple[int, ...]]:
    pins = []
    lengths = []
    for path in paths:
        data = (_PACKAGE / path.removeprefix("src/pit_research_lab/")).read_bytes()
        pins.append(CodePin(path, sha256(data).hexdigest()))
        lengths.append(len(data))
    return tuple(pins), tuple(lengths)


def implementation_observation() -> CodeObservation:
    """Read this installation's kernel files without making a Git or trust claim."""
    pins, lengths = _package_pins((*CODE_PATHS, *S3_CODE_PATHS))
    return CodeObservation(
        "UNKNOWN",
        "UNKNOWN",
        pins,
        lengths,
        "UNKNOWN",
    )


def _derived_observation() -> CodeObservation:
    base = implementation_observation()
    pins, lengths = _package_pins(S4_CODE_PATHS)
    return replace(
        base,
        observed_working_files=base.observed_working_files + pins,
        byte_lengths=base.byte_lengths + lengths,
    )


def _ratio_observation() -> RatioCodeObservation:
    pins, lengths = _package_pins(RATIO_CODE_PATHS)
    return RatioCodeObservation(_derived_observation(), pins, lengths)


def observe_causal_implementation() -> B03CodeObservation:
    """Return actual package observations for binding a causal request."""
    pins, lengths = _package_pins(B03_CODE_PATHS)
    return B03CodeObservation(_ratio_observation(), pins, lengths)


def evaluate_slice(context: SemanticContext, request: EvidenceRequest, /) -> SliceResult:
    """Evaluate the supplied request; the result retains its diagnostic scope."""
    return _evaluate_slice(context, request, implementation_observation())


def evaluate_asof(request: AsOfRequest, /) -> AsOfSelectionResult:
    """Qualify candidates and revision notices at the supplied cutoff."""
    return _evaluate_asof(request, implementation_observation())


def evaluate_derived(
    specification: FeatureSpec, slots: tuple[DependencySlot, ...], /
) -> DerivedResult:
    """Re-evaluate all declared source requests before deriving a value."""
    return _evaluate_derived(specification, slots, _derived_observation())


def evaluate_ratio(
    specification: RatioFeatureSpec,
    sum_specification: FeatureSpec,
    slots: tuple[DependencySlot, ...],
    /,
) -> RatioResult:
    """Evaluate the declared inputs and ratio at their bound cutoff."""
    return _evaluate_ratio(specification, sum_specification, slots, _ratio_observation())


def evaluate_causal(request: B03Request, /) -> B03Result | B03Refusal | BlockingFailure:
    """Evaluate a bound causal request without observing a checkout."""
    return _evaluate_causal(request, observe_causal_implementation())
