from __future__ import annotations

import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from src.skill.tool_lease import (
    LeaseError,
    ToolLease,
    claim_receipt,
    issue_lease,
    parent_hash_of,
    receipt_matches,
    verify_receipt,
)
from src.skill.governor import Governor


class TestToolLease(unittest.TestCase):
    def _lease(self, **kw):
        base = dict(
            tools=frozenset({"fetch", "parse", "diff"}),
            token_budget=800,
            wall_s=30.0,
            parent_hash="abc",
            issued_at=1000.0,
        )
        base.update(kw)
        return ToolLease(**base)

    def test_unlisted_tool_raises_outside(self):
        lease = self._lease()
        with self.assertRaises(LeaseError) as ctx:
            lease.allow("browser", 1001.0, 10)
        self.assertIn("outside", str(ctx.exception))

    def test_expired_raises_expired(self):
        lease = self._lease()
        with self.assertRaises(LeaseError) as ctx:
            lease.allow("fetch", 1031.0, 10)
        self.assertIn("expired", str(ctx.exception))

    def test_over_budget_raises_budget(self):
        lease = self._lease()
        with self.assertRaises(LeaseError) as ctx:
            lease.allow("parse", 1002.0, 801)
        self.assertIn("budget", str(ctx.exception))

    def test_receipt_stable_and_sensitive(self):
        a = claim_receipt("abc", ["fetch", "diff"], {"price": 12})
        b = claim_receipt("abc", ["fetch", "diff"], {"price": 12})
        c = claim_receipt("abc", ["fetch", "diff"], {"price": 13})
        self.assertEqual(a["receipt"], b["receipt"])
        self.assertNotEqual(a["receipt"], c["receipt"])
        self.assertTrue(verify_receipt(a))
        self.assertTrue(receipt_matches(a, b))

    def test_invalid_construction_valueerror(self):
        with self.assertRaises(ValueError):
            self._lease(token_budget=-1)
        with self.assertRaises(ValueError):
            self._lease(wall_s=0)
        with self.assertRaises(ValueError):
            self._lease(parent_hash="")
        with self.assertRaises(ValueError):
            ToolLease(tools="abc", token_budget=1, wall_s=1.0, parent_hash="p", issued_at=0.0)
        with self.assertRaises(ValueError):
            ToolLease(tools={1}, token_budget=1, wall_s=1.0, parent_hash="p", issued_at=0.0)
        with self.assertRaises(ValueError):
            self._lease(scope="")
        with self.assertRaises(ValueError):
            self._lease(issued_at="x")

    def test_tools_conversion_from_list(self):
        lease = ToolLease(tools=["fetch", "parse"], token_budget=1, wall_s=1.0, parent_hash="p", issued_at=0.0)
        self.assertIsInstance(lease.tools, frozenset)
        self.assertEqual(lease.tools, frozenset({"fetch", "parse"}))

    def test_is_expired_and_remaining_tokens(self):
        lease = self._lease()
        self.assertFalse(lease.is_expired(1000.0))
        self.assertTrue(lease.is_expired(1031.0))
        self.assertEqual(lease.remaining_tokens(10), 790)
        self.assertEqual(lease.remaining_tokens(10000), 0)

    def test_parent_hash_of_deterministic_and_sensitive(self):
        a = parent_hash_of({"x": 1, "y": 2})
        b = parent_hash_of({"y": 2, "x": 1})
        c = parent_hash_of({"x": 2, "y": 2})
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_issue_lease_binds_parent_hash(self):
        claim = {"mission": "m"}
        lease = issue_lease(claim, tools={"fetch"}, token_budget=1, wall_s=1.0, issued_at=0.0)
        self.assertEqual(lease.parent_hash, parent_hash_of(claim))

    def test_verify_receipt_valid_and_tampered(self):
        r = claim_receipt("ph", ["fetch"], {"v": 1})
        self.assertTrue(verify_receipt(r))
        # tamper claim
        self.assertFalse(verify_receipt({**r, "claim": {"v": 2}}))
        # tamper trace
        self.assertFalse(verify_receipt({**r, "trace": ["x"]}))
        # tamper parent
        self.assertFalse(verify_receipt({**r, "parent": "other"}))
        # tamper receipt
        self.assertFalse(verify_receipt({**r, "receipt": "0" * 64}))
        # missing field
        incomplete = {k: v for k, v in r.items() if k != "receipt"}
        self.assertFalse(verify_receipt(incomplete))

    def test_governor_gate(self):
        tmp = tempfile.mkdtemp()
        gov = Governor(audit_path=str(Path(tmp) / "audit.jsonl"))
        lease = issue_lease(
            {"m": 1}, tools={"fetch"}, token_budget=10, wall_s=10.0, issued_at=0.0,
            governor=gov, scope="exec",
        )
        with self.assertRaises(LeaseError):
            lease.allow("fetch", 1.0, 0)
        gov.request_elevation({"exec"}, reason="test", auto_confirm=True)
        lease.allow("fetch", 1.0, 0)  # should not raise

    def test_no_widening_frozen(self):
        lease = self._lease()
        with self.assertRaises((FrozenInstanceError, AttributeError)):
            lease.tools = frozenset({"x"})  # type: ignore[misc]

    def test_time_boundary_allowed(self):
        lease = self._lease(issued_at=1000.0, wall_s=30.0)
        # now == issued_at + wall_s is allowed (strict >)
        lease.allow("fetch", 1030.0, 10)

    def test_budget_boundary_allowed(self):
        lease = self._lease()
        lease.allow("parse", 1002.0, 800)


if __name__ == "__main__":
    unittest.main()
