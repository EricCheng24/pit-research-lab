"""Synthetic evaluation prices available only after the decision census."""

from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from typing import Any

from pit_research_lab.domain import contracts as d
from pit_research_lab.domain.pit_slice import evaluate_slice
from pit_research_lab.environment.decisions import (
    CALENDAR_SHA,
    CUTOFFS_SHA,
    ISSUERS,
    F5Error,
    digest,
    require,
)
from pit_research_lab.pit.evaluation import implementation_observation
from pit_research_lab.research import panel as f2


def pinned_body() -> dict[str, Any]:
    body = f2.synthetic_source()
    require(
        digest(body["calendar"]) == CALENDAR_SHA
        and digest(body["cutoffs"]) == CUTOFFS_SHA
        and tuple(body["issuers"]) == ISSUERS,
        "CALENDAR_PIN",
    )
    return body


@dataclass(frozen=True, slots=True)
class QualifiedMark:
    issuer: str
    session: str
    close_time: str
    available_at: str
    value_ticks: int
    unit: str
    basis: str
    source_id: str
    version_id: str
    source_digest: str
    native_s1_state: str
    native_s2_state: str
    native_reason: str
    evaluation_asof: str
    invocation: str = "RUN"
    witness_kind: str = "PINNED_AUTHORED_DELIVERY"
    original_publication_state: str = "NOT_PROVIDED_IN_PRICE_ROW"
    diagnostic_only: bool = True
    trust: str = "NOT_TRUSTED_PIT_EVIDENCE"
    disposition: str = "INTEGRATED_PROVISIONAL"
    admission_eligible: bool = False
    source_authentication: str = "NOT_ESTABLISHED"
    non_if03: bool = True
    witness_time: str = ""
    native_s1_reason: str = "NONE"


class EvaluationPrices:
    """Only the evaluator owns this object. Constructor requires a sealed barrier."""

    def __init__(self, barrier: Any) -> None:
        # Local import prevents an evaluator capability in decision DTO modules.
        from pit_research_lab.environment.decisions import verify_barrier

        verify_barrier(barrier)
        self.__barrier = barrier
        self.__body = pinned_body()
        self.__dataset = digest(self.__body)
        self.__calendar = {r["date"]: r for r in self.__body["calendar"]}
        self.__rows = {(r["issuer"], r["session"]): r for r in self.__body["prices"]}
        require(len(self.__rows) == len(self.__body["prices"]) == 2790, "PRICE_GRID")
        self.__code = implementation_observation()
        self.reads = 0
        self.native_invocations = 0
        self.qualified_reads = 0
        self.last_qualification: dict[str, Any] = {"invocation": "NOT_RUN"}

    def read_mark(self, issuer: str, session: str, evaluation_asof: str) -> QualifiedMark:
        from pit_research_lab.environment.decisions import verify_barrier

        verify_barrier(self.__barrier)
        require(self.reads < 5000, "MARK_BUDGET")
        self.reads += 1
        self.last_qualification = {"invocation": "NOT_RUN"}
        calendar = self.__calendar.get(session)
        require(
            issuer in ISSUERS and calendar is not None and calendar["status"] == "SESSION",
            "PRICE_IDENTITY",
        )
        assert calendar is not None
        row = self.__rows.get((issuer, session))
        require(row is not None, "MISSING_MARK")
        assert row is not None
        f2.closed(row, "id issuer session value available_at unit basis")
        close = calendar["close"]
        require(
            row["id"] == f"{issuer}-CLOSE-{session}"
            and row["issuer"] == issuer
            and row["session"] == session,
            "PRICE_VERSION_IDENTITY",
        )
        require(
            type(row["value"]) is int
            and 0 < row["value"] < 2**63
            and row["unit"] == "NTD_price_ticks_1e4"
            and row["basis"] == "unadjusted-synthetic-v1",
            "PRICE_VALUE",
        )
        require(
            f2.instant(row["available_at"]) == f2.instant(close) + timedelta(seconds=1)
            and f2.instant(row["available_at"]) <= f2.instant(evaluation_asof),
            "PRICE_AVAILABILITY",
        )
        require(evaluation_asof == row["available_at"], "PRICE_ASOF")
        day = date.fromisoformat(session)
        source = f2._notice(
            row, "synthetic_close_price", (day, day), row["id"], row["value"], row["unit"]
        )
        context = f2._context(
            (f2.instant(evaluation_asof) + timedelta(seconds=1)).isoformat(),
            row["id"],
            self.__dataset,
            self.__code,
        )
        self.native_invocations += 1
        actual = evaluate_slice(context, source.request, self.__code)
        self.last_qualification = {
            "invocation": "RUN",
            "s1_state": getattr(actual.s1, "state", "FAILURE"),
            "s1_reason": getattr(actual.s1, "reason", getattr(actual.s1, "code", "NONE")),
            "s2_state": getattr(actual.s2, "state", "FAILURE"),
            "s2_reason": getattr(actual.s2, "reason", getattr(actual.s2, "code", "NONE")),
        }
        for result in (actual.s1, actual.s2):
            if isinstance(result, d.BlockingFailure):
                raise F5Error("PRICE_QUALIFICATION_" + result.code)
        assert not isinstance(actual.s1, d.BlockingFailure)
        assert not isinstance(actual.s2, d.BlockingFailure)
        require(
            actual.s1.state == "BOUND"
            and actual.s2.state == "SUPPORTED"
            and isinstance(actual.s1.source_amount, d.Known),
            "PRICE_UNAVAILABLE",
        )
        assert isinstance(actual.s1.source_amount, d.Known)
        require(actual.s1.source_amount.value == row["value"], "PRICE_VALUE_MISMATCH")
        require(
            actual.diagnostic_only
            and not actual.admission_eligible
            and actual.source_authentication == "NOT_ESTABLISHED"
            and actual.trust == "NOT_TRUSTED_PIT_EVIDENCE",
            "PRICE_TRUST_FLAGS",
        )
        self.qualified_reads += 1
        return QualifiedMark(
            issuer,
            session,
            close,
            row["available_at"],
            row["value"],
            row["unit"],
            row["basis"],
            row["id"],
            row["id"] + "-VERSION",
            sha256(source.request.content.raw_bytes).hexdigest(),
            actual.s1.state,
            actual.s2.state,
            actual.s2.reason,
            evaluation_asof,
            witness_time=row["available_at"],
            native_s1_reason=str(getattr(actual.s1, "reason", "NONE")),
        )
