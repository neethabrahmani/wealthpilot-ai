"""Execution engine: approval/rejection flow, atomicity, idempotency, kill switch."""

from dataclasses import replace
from decimal import Decimal

import pytest

from factories import PRICES, UNIVERSE, cash_portfolio, conservative_policy, moderate_policy, order, snapshot
from wealthpilot.compliance import PreTradeGate, RuleResult
from wealthpilot.compliance.results import Decision
from wealthpilot.domain import ExecutionStatus, Order, Side, Verdict
from wealthpilot.execution import ExecutionEngine

D = Decimal


@pytest.fixture
def engine():
    e = ExecutionEngine(UNIVERSE)
    e.register_client(moderate_policy("C001"), cash_portfolio("C001"))
    e.register_client(conservative_policy("C002"), cash_portfolio("C002"))
    return e


def test_approved_buy_fills_and_reconciles(engine):
    r = engine.submit(order("BLUE", 10), snapshot())
    assert r.filled, r.reasons
    pf = engine.portfolio("C001")
    # 10 * 150 = 1500, fee 5bps = 0.75
    assert pf.positions == {"BLUE": 10} and pf.cash == D("98499.25")
    assert r.fill.fee == D("0.75")
    kinds = [e.kind for e in engine.audit.events]
    assert kinds[-2:] == ["DECISION", "FILL"]
    assert engine.audit.verify()


def test_rejected_order_changes_nothing(engine):
    before = engine.portfolio("C001")
    r = engine.submit(order("TOBAC", 1), snapshot())  # excluded sector
    assert r.status is ExecutionStatus.REJECTED
    assert any("SUIT_SECTOR_EXCLUDED" in x for x in r.reasons)
    assert engine.portfolio("C001") is before
    assert engine.fills("C001") == ()


def test_buy_then_sell_roundtrip(engine):
    assert engine.submit(order("BLUE", 10, order_id="O1"), snapshot()).filled
    assert engine.submit(order("BLUE", 10, Side.SELL, order_id="O2"), snapshot()).filled
    pf = engine.portfolio("C001")
    assert pf.positions == {} and pf.cash == D("100000") - D("1.50")


def test_duplicate_order_id_never_fills_twice(engine):
    assert engine.submit(order("BLUE", 10, order_id="X"), snapshot()).filled
    r = engine.submit(order("BLUE", 10, order_id="X"), snapshot())
    assert r.reasons == ("DUPLICATE_ORDER_ID",)
    assert engine.portfolio("C001").quantity("BLUE") == 10


def test_rejected_order_id_cannot_be_replayed(engine):
    engine.submit(order("TOBAC", 1, order_id="Y"), snapshot())
    assert engine.submit(order("BLUE", 1, order_id="Y"), snapshot()).reasons == ("DUPLICATE_ORDER_ID",)


def test_unknown_client(engine):
    r = engine.submit(order(client_id="NOBODY"), snapshot())
    assert r.reasons == ("UNKNOWN_CLIENT",)


def test_unhashable_order_id_fails_closed(engine):
    r = engine.submit(Order(["id"], "C001", "BLUE", Side.BUY, 1), snapshot())  # type: ignore[arg-type]
    assert r.status is ExecutionStatus.REJECTED


def test_garbage_snapshot_fails_closed(engine):
    r = engine.submit(order(), None)  # type: ignore[arg-type]
    assert r.status is ExecutionStatus.REJECTED
    assert engine.portfolio("C001").cash == D("100000.00")


def test_policy_downgrade_blocks_new_buys_allows_sells(engine):
    assert engine.submit(order("BLUE", 10, order_id="1"), snapshot()).filled
    engine.update_policy(conservative_policy("C001", max_order_weight=D("1")))
    assert not engine.submit(order("BLUE", 1, order_id="2"), snapshot()).filled
    assert engine.submit(order("BLUE", 10, Side.SELL, order_id="3"), snapshot()).filled


# ---------------------------------------------------- defence in depth


class RubberStampGate(PreTradeGate):
    """A compromised gate that approves everything with valid-looking tokens."""

    def evaluate(self, o, policy, portfolio, snap):
        from wealthpilot.compliance.gate import order_fingerprint, state_fingerprint
        from wealthpilot.compliance.projection import project
        from wealthpilot.compliance.results import ApprovalToken
        proj = project(o, portfolio, snap.quotes[o.symbol].price, self.config.fee_bps)
        ofp, sfp = order_fingerprint(o), state_fingerprint(portfolio, policy, snap)
        return Decision(o, Verdict.APPROVED, (RuleResult("STAMP", True, "ok"),), proj,
                        ApprovalToken(ofp, sfp, self._sign(ofp, sfp)))


def test_invariant_checker_catches_compromised_gate_and_halts():
    e = ExecutionEngine(UNIVERSE, gate=RubberStampGate(UNIVERSE))
    e.register_client(conservative_policy("C001"), cash_portfolio("C001"))
    r = e.submit(order("LEV3X", 10), snapshot())  # wildly unsuitable
    assert r.status is ExecutionStatus.HALTED
    assert any(v.startswith("I5") for v in r.reasons)
    assert e.portfolio("C001").positions == {}  # nothing committed
    assert e.halted
    # kill switch: even a perfectly good order is now refused
    r2 = e.submit(order("GOVB", 1, order_id="O-2"), snapshot())
    assert r2.status is ExecutionStatus.REJECTED and "ENGINE_HALTED" in r2.reasons[0]
    assert e.audit.of_kind("INVARIANT_VIOLATION")


class ForgingGate(PreTradeGate):
    """Approves, but with a forged token."""

    def evaluate(self, o, policy, portfolio, snap):
        d = super().evaluate(o, policy, portfolio, snap)
        if d.approval is None:
            return d
        return replace(d, approval=replace(d.approval, signature="0" * 64))


def test_forged_approval_token_rejected():
    e = ExecutionEngine(UNIVERSE, gate=ForgingGate(UNIVERSE))
    e.register_client(moderate_policy("C001"), cash_portfolio("C001"))
    r = e.submit(order("BLUE", 1), snapshot())
    assert r.reasons == ("APPROVAL_TOKEN_INVALID",)
    assert e.portfolio("C001").positions == {}


def test_price_drift_breach_then_corrective_sell():
    e = ExecutionEngine(UNIVERSE)
    e.register_client(moderate_policy("C001"), cash_portfolio("C001"))
    assert e.submit(order("BLUE", 60, order_id="b"), snapshot(0)).filled  # ~9%
    rally = snapshot(1, {**PRICES, "BLUE": D("300.00")})  # now ~16.5%: passive breach
    assert not e.submit(order("BLUE", 1, order_id="b2"), rally).filled
    assert e.submit(order("BLUE", 20, Side.SELL, order_id="s"), rally).filled
    assert not e.halted
