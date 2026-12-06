"""Property-based invariant proofs (Hypothesis).

For randomly generated clients, starting portfolios (possibly already in
breach), price paths and adversarial order streams, every one of these must
hold:

P1  every executed trade was suitable for the client (checked by an oracle)
P2  no executed trade created or worsened any limit breach
P3  cash never negative, no short positions, quantities are positive ints
P4  ledger reconciles exactly: cash and units only change by fills
P5  rejected orders never change the portfolio
P6  the gate and the independent post-trade checker never disagree (engine never halts)
P7  audit chain verifies; one FILL per filled order, each preceded by an APPROVED decision
P8  determinism: the same inputs produce the same audit log hash
"""

from __future__ import annotations

from decimal import Decimal

from hypothesis import event, given, note, strategies as st

from factories import UNIVERSE
from strategies import (CID, SYMBOLS, build_order, mostly_cash_portfolios, order_specs, policies, portfolios,
                        price_maps, realistic_policies)
from wealthpilot.compliance import PreTradeGate, measure_breaches
from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.domain import ExecutionStatus, MarketSnapshot, Side
from wealthpilot.domain.money import ZERO, fee_for, to_money
from wealthpilot.execution import ExecutionEngine

FEE_BPS = Decimal("5")


def nav_of(pf, snap):
    return pf.cash + sum((snap.quotes[s].price * q for s, q in pf.positions.items()), ZERO)


def run_scenario(policy, start, price_path, specs):
    """Drive the engine; return (engine, list of (report, before, after, snapshot, order))."""
    engine = ExecutionEngine(UNIVERSE)
    engine.register_client(policy, start)
    trace = []
    for i, spec in enumerate(specs):
        snap = MarketSnapshot.from_prices(i // 3, price_path[(i // 3) % len(price_path)])
        before = engine.portfolio(CID)
        o = build_order(spec, f"O{i}", nav_of(before, snap),
                        lambda s: snap.quotes[s].price if s in snap.quotes else None)
        report = engine.submit(o, snap)
        trace.append((report, before, engine.portfolio(CID), snap, o))
    return engine, trace


scenario = dict(
    policy=policies(),
    start=portfolios(),
    price_path=st.lists(price_maps(), min_size=1, max_size=4),
    specs=st.lists(order_specs(), min_size=1, max_size=25),
)


realistic = dict(
    policy=realistic_policies(),
    start=mostly_cash_portfolios(),
    price_path=st.lists(price_maps(), min_size=1, max_size=4),
    specs=st.lists(order_specs(), min_size=5, max_size=25),
)

FILL_COUNTS: dict[str, list[int]] = {"adversarial": [], "realistic": []}


@given(**scenario)
def test_no_bad_trade_executes_adversarial_clients(policy, start, price_path, specs):
    FILL_COUNTS["adversarial"].append(check_scenario(policy, start, price_path, specs))


@given(**realistic)
def test_no_bad_trade_executes_realistic_clients(policy, start, price_path, specs):
    FILL_COUNTS["realistic"].append(check_scenario(policy, start, price_path, specs))


def test_property_tests_are_not_vacuous():
    """Guard: the realistic suite must actually execute many trades, or P1-P7 prove nothing."""
    FILL_COUNTS["realistic"].clear()
    test_no_bad_trade_executes_realistic_clients()  # re-run the property (deterministic profile)
    counts = FILL_COUNTS["realistic"]
    print(f"\nrealistic scenarios={len(counts)} with_fills={sum(1 for c in counts if c)} total_fills={sum(counts)}")
    with_fills = sum(1 for c in counts if c > 0)
    assert with_fills / len(counts) >= 0.5, f"only {with_fills}/{len(counts)} scenarios filled anything"
    assert sum(counts) >= 500, f"only {sum(counts)} fills in total"


def check_scenario(policy, start, price_path, specs) -> int:
    engine, trace = run_scenario(policy, start, price_path, specs)
    filled = 0
    for report, before, after, snap, o in trace:
        if report.status is ExecutionStatus.FILLED:
            filled += 1
            # P1 suitability oracle
            assert suitability_violations(o, policy, UNIVERSE) == []
            if o.side is Side.BUY:
                inst = UNIVERSE[o.symbol]
                assert inst.risk_rating <= policy.risk_tolerance
                assert inst.risk_rating <= policy.objective.max_product_risk
                assert inst.sector not in policy.excluded_sectors
                assert inst.symbol not in policy.excluded_symbols
                assert policy.allow_complex_products or not inst.complex_product
            assert not policy.trading_suspended
            # P2 no breach created or worsened
            b0 = measure_breaches(before, policy, snap, UNIVERSE)
            b1 = measure_breaches(after, policy, snap, UNIVERSE)
            for label, excess in b1.items():
                assert excess <= b0.get(label, ZERO), (label, excess, b0.get(label))
            # P4 exact reconciliation
            notional = to_money(snap.quotes[o.symbol].price * o.quantity)
            fee = fee_for(notional, FEE_BPS)
            sign = 1 if o.side is Side.BUY else -1
            assert after.cash == before.cash - sign * notional - fee
            assert after.quantity(o.symbol) == before.quantity(o.symbol) + sign * o.quantity
            assert notional <= policy.max_order_weight * nav_of(before, snap)
            for s in SYMBOLS:
                if s != o.symbol:
                    assert after.quantity(s) == before.quantity(s)
        else:
            # P5 rejection changes nothing
            assert after is before
        # P3 hard invariants after every step
        assert after.cash >= 0
        assert all(isinstance(q, int) and q > 0 for q in after.positions.values())
    note(f"filled={filled} of {len(trace)}")
    event("no fills" if not filled else ("1-4 fills" if filled < 5 else ">=5 fills"))
    # P6 the two independent implementations agree
    assert not engine.halted
    # P7 audit
    assert engine.audit.verify()
    fills = engine.audit.of_kind("FILL")
    assert len(fills) == filled == len(engine.fills(CID))
    approved = {e.payload["order"]["order_id"] for e in engine.audit.of_kind("DECISION")
                if e.payload["verdict"] == "approved"}
    assert {f.payload["fill"]["order_id"] for f in fills} <= approved
    return filled


@given(**scenario)
def test_deterministic_replay(policy, start, price_path, specs):
    e1, _ = run_scenario(policy, start, price_path, specs)
    e2, _ = run_scenario(policy, start, price_path, specs)
    assert e1.audit.head == e2.audit.head  # P8
    assert e1.portfolio(CID) == e2.portfolio(CID)


@given(policy=policies(), start=portfolios(), prices=price_maps(), spec=order_specs())
def test_gate_is_total_and_never_raises(policy, start, prices, spec):
    """Whatever the input, the gate returns a Decision; approval implies every rule passed."""
    gate = PreTradeGate(UNIVERSE)
    snap = MarketSnapshot.from_prices(0, prices)
    o = build_order(spec, "O", nav_of(start, snap), lambda s: snap.quotes.get(s) and snap.quotes[s].price)
    d = gate.evaluate(o, policy, start, snap)
    if d.approved:
        assert d.results and all(r.passed is True for r in d.results)
        assert gate.verify(d, start, policy, snap)
    else:
        assert d.failures  # every rejection is explained


@given(policy=policies(), start=portfolios(), prices=price_maps(), spec=order_specs(),
       shrink=st.integers(1, 99))
def test_tightening_a_limit_never_turns_rejection_into_approval(policy, start, prices, spec, shrink):
    """Monotonicity: a stricter policy can only reject more orders."""
    from dataclasses import replace
    gate = PreTradeGate(UNIVERSE)
    snap = MarketSnapshot.from_prices(0, prices)
    o = build_order(spec, "O", nav_of(start, snap), lambda s: snap.quotes.get(s) and snap.quotes[s].price)
    factor = Decimal(shrink) / 100
    strict = replace(policy, max_position_weight=policy.max_position_weight * factor,
                     max_sector_weight=policy.max_sector_weight * factor,
                     max_order_weight=max(policy.max_order_weight * factor, Decimal("0.0001")))
    loose_ok = gate.evaluate(o, policy, start, snap).approved
    strict_ok = gate.evaluate(o, strict, start, snap).approved
    assert not (strict_ok and not loose_ok)
