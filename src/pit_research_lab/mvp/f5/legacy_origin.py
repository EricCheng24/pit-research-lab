"""Historical F5 artifact admission and its original owner-witness contract."""

import hmac
import os
import secrets
import stat
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Any

from pit_research_lab.environment.decisions import DecisionObservation, hex64, require
from pit_research_lab.evaluation import research_replay as f3_replay
from pit_research_lab.evaluation.policy_inputs import verify_semantics
from pit_research_lab.mvp.research_vslice.contracts import research_bytes
from pit_research_lab.research import panel as f2

_ORIGIN_KEY = secrets.token_bytes(32)

F3_PINS = {
    "contracts.py": "f5fb3ff7e3248e4cc756380e5deb4dd66d6c39eda9f5b8df867ba92652e3e635",
    "experiment.py": "d47e747f6d8b9882c70879a53fdf3f5cc91afc8733d7bf7bc91e9ea3844bf9d7",
    "replay.py": "a40897a91b3780b149eab25b0f2c47ddc3e1b5618f3cd46e3569a91fffbe45fd",
}


@dataclass(frozen=True, slots=True)
class ProducerOrigin:
    """Out-of-band Owner-established execution receipt, never inferred from F3 JSON.

    The trusted caller must establish this receipt separately. CLI deliberately
    cannot promote --f3-evidence-sha256 alone to an origin. Hostile callers are not
    sandboxed. No origin receipt has been supplied for the initial implementation.
    """

    directory: Path
    evidence_sha256: str
    producer_head: str
    python: str
    implementation: str
    source_pins: tuple[tuple[str, str, int], ...]
    receipt_id: str
    _grant: bytes = field(default=b"", repr=False, compare=False)

    def semantic(self) -> dict[str, Any]:
        return {
            "evidence_sha256": self.evidence_sha256,
            "producer_head": self.producer_head,
            "python": self.python,
            "implementation": self.implementation,
            "source_pins": [list(x) for x in self.source_pins],
            "receipt_id": self.receipt_id,
        }


def _establish_owner_origin(origin: ProducerOrigin) -> ProducerOrigin:
    """Trusted embedding only AFTER external Owner receipt/origin establishment.

    Called only after the explicitly injected trusted witness returns. This
    process-local grant binds the separately established receipt; it does not
    prove execution, authenticate a third party or provide hostile-code isolation.
    """
    body = {"directory": str(origin.directory), "receipt": origin.semantic()}
    return replace(origin, _grant=hmac.digest(_ORIGIN_KEY, research_bytes(body), "sha256"))


# A callable is a cooperative trusted-embedding capability, not external proof.
# It is never loaded from a CLI flag, environment variable or receipt file.
OriginWitness = Callable[[Path, str], ProducerOrigin]


def establish_from_witness(
    directory: Path | None, expected: str | None, witness: OriginWitness | None
) -> ProducerOrigin:
    """Gate A: bind an independently verified execution receipt in THIS process.

    The authorized embedding must supply trusted code which independently checks
    original execution/witness evidence and returns its ProducerOrigin record.
    The embedding must repeat that check in every fresh process; serialize only
    the external receipt, never a grant. No implementation of that external
    authority is provided here. An arbitrary callable is not authenticated by us.

    This function checks only the returned record's request binding, then grants
    local cooperative use. Gate B (original artifact/attempt/closure) and gate C
    (source semantics) remain mandatory inside import_f3. A unit witness is not
    a genuine producer. Default command-line execution supplies no witness.
    """
    require(directory is not None and expected is not None and callable(witness), "BLOCKED_INPUT")
    assert directory is not None and expected is not None and witness is not None
    hex64(expected)
    receipt = witness(directory, expected)
    require(type(receipt) is ProducerOrigin, "ORIGIN_WITNESS_RECORD")
    require(
        receipt.directory == directory
        and receipt.evidence_sha256 == expected
        and type(receipt.receipt_id) is str
        and bool(receipt.receipt_id),
        "ORIGIN_WITNESS_BINDING",
    )
    require(receipt._grant == b"", "ORIGIN_WITNESS_REUSED_GRANT")
    return _establish_owner_origin(receipt)


def regular_bytes(path: Path, *, limit: int = 64 * 1024 * 1024) -> bytes:
    require(path.is_absolute() and ".." not in path.parts, "UNSAFE_INPUT_PATH")
    require(not any(p.is_symlink() for p in (path, *path.parents)), "INPUT_SYMLINK")
    m = path.lstat()
    require(
        stat.S_ISREG(m.st_mode)
        and m.st_uid == os.getuid()
        and not m.st_mode & 0o022
        and m.st_size <= limit,
        "INPUT_FILE",
    )
    raw = path.read_bytes()
    require(len(raw) == m.st_size and len(raw) <= limit, "INPUT_DRIFT")
    return raw


def require_origin(
    directory: Path | None, expected: str | None, origin: ProducerOrigin | None
) -> ProducerOrigin:
    require(origin is not None and directory is not None and expected is not None, "BLOCKED_INPUT")
    assert origin is not None and directory is not None and expected is not None
    grant_body = {"directory": str(origin.directory), "receipt": origin.semantic()}
    require(
        hmac.compare_digest(
            origin._grant, hmac.digest(_ORIGIN_KEY, research_bytes(grant_body), "sha256")
        ),
        "PRODUCER_ORIGIN_NOT_ESTABLISHED",
    )
    hex64(expected)
    require(
        type(origin) is ProducerOrigin
        and origin.directory == directory
        and origin.evidence_sha256 == expected
        and bool(origin.receipt_id),
        "PRODUCER_ORIGIN",
    )
    require(
        len(origin.producer_head) == 40
        and bool(origin.python)
        and origin.implementation == "CPython",
        "PRODUCER_ORIGIN",
    )
    require(
        directory.is_absolute()
        and ".." not in directory.parts
        and not any(p.is_symlink() for p in (directory, *directory.parents)),
        "UNSAFE_INPUT_PATH",
    )
    m = directory.lstat()
    require(
        stat.S_ISDIR(m.st_mode) and m.st_uid == os.getuid() and stat.S_IMODE(m.st_mode) == 0o700,
        "PRODUCER_ROOT",
    )
    require(not directory.is_relative_to(f2.ROOT), "INPUT_IN_CHECKOUT")
    names = {n + ".json" for n in (*f3_replay.ARTIFACTS, "evidence", "attempt")}
    require({p.name for p in directory.iterdir()} == names, "ARTIFACT_INVENTORY")
    raw = {n: regular_bytes(directory / n) for n in sorted(names)}
    require(sum(map(len, raw.values())) <= 256 * 1024 * 1024, "ARTIFACT_BUDGET")
    require(sha256(raw["evidence.json"]).hexdigest() == expected, "PRODUCER_EVIDENCE_PIN")
    return origin


def artifact(directory: Path, name: str) -> dict[str, Any]:
    value = f2.decode(regular_bytes(directory / (name + ".json")))
    f2.closed(value, "schema non_if03 payload")
    require(value["non_if03"] is True and type(value["payload"]) is dict, "ARTIFACT_SCHEMA")
    result: dict[str, Any] = value["payload"]
    return result


def validate_provenance(spec: dict[str, Any], origin: ProducerOrigin) -> None:
    p = spec["provenance"]
    require(
        p["base_head"] == origin.producer_head
        and p["code_claim"] == "ACTUAL_UNCOMMITTED_WORKTREE_BYTES_NOT_HEAD_CONTENT",
        "PRODUCER_PROVENANCE",
    )
    require(
        p["runtime"] == {"python": origin.python, "implementation": origin.implementation}
        and origin.python.startswith("3.12."),
        "PRODUCER_RUNTIME",
    )
    recorded = tuple((x["path"], x["sha256"], x["byte_length"]) for x in p["files"])
    require(
        recorded == origin.source_pins
        and tuple(sorted(recorded)) == recorded
        and len(set(x[0] for x in recorded)) == len(recorded),
        "PRODUCER_CODE_PINS",
    )
    current = f3_replay.provenance()["files"]
    require(
        recorded == tuple((x["path"], x["sha256"], x["byte_length"]) for x in current),
        "PRODUCER_CODE_CLOSURE",
    )


def import_f3(
    directory: Path | None, expected: str | None, origin: ProducerOrigin | None
) -> tuple[tuple[DecisionObservation, ...], dict[str, Any]]:
    receipt = require_origin(directory, expected, origin)
    assert directory is not None
    # The independently established origin is checked BEFORE any link verifier.
    for name, pin in F3_PINS.items():
        historical = f2.ROOT / "src/pit_research_lab/mvp/f3_l1" / name
        require(historical.is_file(), "F3_CODE_PIN")
        require(sha256(regular_bytes(historical)).hexdigest() == pin, "F3_CODE_PIN")
    # Gate B: original artifacts, attempt and producer closure; not origin issuance.
    f3_replay.verify_directory(directory)
    values: dict[str, Any] = {n: artifact(directory, n) for n in f3_replay.ARTIFACTS}
    validate_provenance(values["spec"], receipt)
    values["result_ref"] = sha256(regular_bytes(directory / "result.json")).hexdigest()
    panel = f2.load_synthetic_panel()
    # Gate C: exact lawful historical training and OOS prediction reconstruction.
    observations = verify_semantics(values, panel)
    require_origin(directory, expected, origin)
    return observations, receipt.semantic()
