from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import FrozenInstanceError, dataclass
from typing import Any


class LeaseError(Exception):
    """Raised when a ToolLease gate rejects an action."""


@dataclass(frozen=True)
class ToolLease:
    """A sub-agent tool lease.

    Security invariants (AGENTS.md §5): the tool set is frozen and cannot be
    widened; the lease is bound to its parent claim via ``parent_hash``; the
    Governor is the permission authority while the lease is only the tool gate;
    receipts are content-addressed.

    Fields:
      tools: frozenset[str]  - immutable set of permitted tools
      token_budget: int       - token allowance (>= 0)
      wall_s: float          - wall-clock lifetime in seconds (> 0)
      parent_hash: str        - binding to the justifying parent claim
      issued_at: float       - issuance timestamp
      governor: Any          - optional Governor for scope elevation checks
      scope: str             - elevation scope checked against the governor
      lease_id: str          - unique id (auto-generated if empty)
    """

    tools: frozenset[str]
    token_budget: int
    wall_s: float
    parent_hash: str
    issued_at: float
    governor: Any = None
    scope: str = "exec"
    lease_id: str = ""

    def __post_init__(self) -> None:
        # tools: convert any non-str iterable to a frozenset of str; reject str.
        if isinstance(self.tools, str):
            raise ValueError("tools must be a collection of strings, not str")
        if isinstance(self.tools, frozenset):
            converted = self.tools
        else:
            try:
                converted = frozenset(self.tools)
            except TypeError as exc:
                raise ValueError("tools must be an iterable of strings") from exc
        if not all(isinstance(t, str) for t in converted):
            raise ValueError("tools must contain only strings")
        object.__setattr__(self, "tools", converted)

        # token_budget: int >= 0
        if isinstance(self.token_budget, bool) or not isinstance(
            self.token_budget, (int, float)
        ):
            raise ValueError("token_budget must be an int >= 0")
        if isinstance(self.token_budget, float) and not self.token_budget.is_integer():
            raise ValueError("token_budget must be an int >= 0")
        tb = int(self.token_budget)
        if tb < 0:
            raise ValueError("token_budget must be >= 0")
        object.__setattr__(self, "token_budget", tb)

        # wall_s: float > 0
        if isinstance(self.wall_s, bool) or not isinstance(self.wall_s, (int, float)):
            raise ValueError("wall_s must be a number > 0")
        ws = float(self.wall_s)
        if not (ws > 0):
            raise ValueError("wall_s must be > 0")
        object.__setattr__(self, "wall_s", ws)

        # parent_hash: non-empty str
        if not isinstance(self.parent_hash, str) or not self.parent_hash:
            raise ValueError("parent_hash must be a non-empty str")

        # issued_at: float
        if isinstance(self.issued_at, bool) or not isinstance(
            self.issued_at, (int, float)
        ):
            raise ValueError("issued_at must be a number")
        object.__setattr__(self, "issued_at", float(self.issued_at))

        # scope: non-empty str
        if not isinstance(self.scope, str) or not self.scope:
            raise ValueError("scope must be a non-empty str")

        # lease_id: auto-generate if empty
        if not isinstance(self.lease_id, str):
            raise ValueError("lease_id must be a str")
        if not self.lease_id:
            object.__setattr__(self, "lease_id", str(uuid.uuid4()))

    def allow(self, tool: Any, now: float, tokens_spent: int) -> None:
        if now > self.issued_at + self.wall_s:
            raise LeaseError("lease expired")
        if not isinstance(tool, str) or tool not in self.tools:
            raise LeaseError(f"tool {tool!r} is outside the lease")
        if tokens_spent > self.token_budget:
            raise LeaseError("token budget spent")
        if self.governor is not None:
            try:
                elevated = bool(self.governor.is_elevated(self.scope))
            except Exception:
                elevated = False
            if not elevated:
                raise LeaseError(f"Governor: {self.scope} requires elevation.")

    def is_expired(self, now: float) -> bool:
        return now > self.issued_at + self.wall_s

    def remaining_tokens(self, spent: Any) -> int:
        try:
            s = int(spent)
        except (TypeError, ValueError):
            s = 0
        return max(0, self.token_budget - s)


def parent_hash_of(claim: Any) -> str:
    """sha256 of the canonical JSON (sort_keys) of *claim*."""
    if not isinstance(claim, dict):
        raise ValueError("claim must be a dict")
    blob = json.dumps(claim, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def issue_lease(
    parent_claim: Any,
    tools: Any,
    token_budget: int,
    wall_s: float,
    issued_at: float,
    governor: Any = None,
    scope: str = "exec",
    lease_id: str = "",
) -> ToolLease:
    """Controlled issuance path: binds the lease to ``parent_claim``."""
    if not isinstance(parent_claim, dict):
        raise ValueError("parent_claim must be a dict")
    ph = parent_hash_of(parent_claim)
    return ToolLease(
        tools=tools,
        token_budget=token_budget,
        wall_s=wall_s,
        parent_hash=ph,
        issued_at=issued_at,
        governor=governor,
        scope=scope,
        lease_id=lease_id,
    )


def claim_receipt(parent_hash: Any, tool_trace: Any, claim: Any) -> dict:
    """Build a content-addressed receipt. One-field lie changes it."""
    trace = list(tool_trace) if tool_trace is not None else []
    body = {
        "parent": parent_hash,
        "trace": trace,
        "claim": claim,
    }
    blob = json.dumps(
        {"parent": parent_hash, "trace": trace, "claim": claim},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    body["receipt"] = hashlib.sha256(blob).hexdigest()
    return body


def verify_receipt(receipt_obj: Any) -> bool:
    if not isinstance(receipt_obj, dict):
        return False
    if not all(k in receipt_obj for k in ("parent", "trace", "claim", "receipt")):
        return False
    try:
        trace = list(receipt_obj["trace"])
    except (TypeError, ValueError):
        return False
    try:
        blob = json.dumps(
            {
                "parent": receipt_obj["parent"],
                "trace": trace,
                "claim": receipt_obj["claim"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    except (TypeError, ValueError):
        return False
    expected = hashlib.sha256(blob).hexdigest()
    stored = receipt_obj["receipt"]
    return isinstance(stored, str) and stored != "" and stored == expected


def receipt_matches(a: Any, b: Any) -> bool:
    def _r(x: Any) -> Any:
        return x.get("receipt") if isinstance(x, dict) else x

    ra = _r(a)
    rb = _r(b)
    return isinstance(ra, str) and ra != "" and ra == rb


def _selftest() -> None:
    lease = ToolLease(
        tools=frozenset({"fetch", "parse", "diff"}),
        token_budget=800,
        wall_s=30.0,
        parent_hash="abc",
        issued_at=1000.0,
    )
    lease.allow("fetch", 1001.0, 10)

    try:
        lease.allow("browser", 1001.0, 10)
        raise SystemExit("browser was allowed")
    except LeaseError as exc:
        if "outside" not in str(exc):
            raise

    try:
        lease.allow("fetch", 1031.0, 10)
        raise SystemExit("expired lease was allowed")
    except LeaseError as exc:
        if "expired" not in str(exc):
            raise

    try:
        lease.allow("parse", 1002.0, 801)
        raise SystemExit("over-budget lease was allowed")
    except LeaseError as exc:
        if "budget" not in str(exc):
            raise

    # time boundary: equality allowed
    lease.allow("fetch", 1030.0, 10)
    # budget boundary: equality allowed
    lease.allow("parse", 1002.0, 800)

    a = claim_receipt("abc", ["fetch", "diff"], {"price": 12})
    b = claim_receipt("abc", ["fetch", "diff"], {"price": 12})
    c = claim_receipt("abc", ["fetch", "diff"], {"price": 13})
    if a["receipt"] != b["receipt"]:
        raise SystemExit("receipt was not stable")
    if a["receipt"] == c["receipt"]:
        raise SystemExit("receipt ignored the claim")
    if not verify_receipt(a):
        raise SystemExit("verify_receipt rejected valid receipt")
    if verify_receipt({**a, "claim": {"price": 99}}):
        raise SystemExit("verify_receipt accepted tampered receipt")

    # governor gate
    try:
        from src.skill.governor import Governor
    except ImportError:  # pragma: no cover - script-run fallback
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from src.skill.governor import Governor
    import tempfile

    tmpdir = tempfile.mkdtemp()
    gov = Governor(audit_path=f"{tmpdir}/audit.jsonl")
    leased = issue_lease(
        {"m": 1}, tools={"fetch"}, token_budget=10, wall_s=5.0, issued_at=0.0,
        governor=gov, scope="exec",
    )
    try:
        leased.allow("fetch", 1.0, 0)
        raise SystemExit("unelevated governor was allowed")
    except LeaseError as exc:
        if "Governor" not in str(exc) and "requires elevation" not in str(exc):
            raise
    gov.request_elevation({"exec"}, reason="test", auto_confirm=True)
    leased.allow("fetch", 1.0, 0)

    # widening is impossible: frozen dataclass
    try:
        lease.tools = frozenset({"x"})  # type: ignore[misc]
    except (FrozenInstanceError, AttributeError):
        pass
    else:
        raise SystemExit("widening was allowed")

    # issue_lease binds parent
    claim = {"mission": "m"}
    leased2 = issue_lease(claim, tools={"fetch"}, token_budget=1, wall_s=1.0, issued_at=0.0)
    if leased2.parent_hash != parent_hash_of(claim):
        raise SystemExit("issue_lease did not bind parent")

    print("selftest ok")


if __name__ == "__main__":
    _selftest()
