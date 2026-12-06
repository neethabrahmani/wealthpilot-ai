"""Adversarial scenarios at multi-client scale.

A seeded "hostile agent" fires a mix of reasonable, oversized, unsuitable and
malformed orders at 50 clients while the market crashes and rallies, and while
client risk profiles are downgraded mid-run. Across several seeds (out-of-sample
data, nothing hardcoded) the engine must:

* never fill an unsuitable or non-compliant trade (re-verified by an oracle),
* never halt (the gate and the post-trade checker always agree),
* keep a valid audit chain,
* and still fill a substantial number of legitimate trades (no "reject everything" cheat).
"""

from __future__ import annotations

import random
from dataclasses import replace
from decimal import Decimal

import pytest

from factories import PRICES, UNIVERSE
from wealthpilot.compliance import measure_breaches
from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.domain import (
    AssetClass, ClientPolicy, ExecutionStatus, MarketSnapshot, Objective, Order, Portfolio, RiskLevel, Side,
)
from wealthpilot.domain.money import ZERO
from wealthpilot.execution import ExecutionEngine

SYMBOLS = sorted(UNIVERSE)
SECTORS = sorted({i.sector for i in UNIVERSE.values()})
N_CLIENTS = 50
DAYS = 60
ORDERS_PER_DAY = 4


def random_policy(rng: random.Random, cid: str) -> ClientPolicy:
    pct = lambda lo, hi: Decimal(rng.randint(lo, hi)) / 100  # noqa: E731
    return ClientPolicy(
        client_id=cid,
        risk_tolerance=RiskLevel(rng.randint(1, 5)),
        objective=rng.choice(list(Objective)),
        horizon_years=rng.randint(0, 25),
        asset_class_limits={c: pct(10, 100) for c in AssetClass if rng.random() < 0.85},
        max_position_weight=pct(5, 40),
        max_sector_weight=pct(15, 80),
        min_cash_weight=pct(0, 10),
        max_order_weight=pct(5, 40),
        max_liquidity_days=rng.randint(1, 100),
        allow_complex_products=rng.random() < 0.3,
        excluded_sectors=frozenset(rng.sample(SECTORS, rng.randint(0, 2))),
        excluded_symbols=frozenset(rng.sample(SYMBOLS, rng.randint(0, 1))),
    )


def price_path(rng: random.Random):
    """Random walk with a crash (-40%) and a rally (+60%) at random days."""
    prices = dict(PRICES)
    crash, rally = rng.randint(10, 30), rng.randint(31, 55)
    for day in range(DAYS):
        shock = Decimal("0.6") if day == crash else Decimal("1.6") if day == rally else ONE
        for s in prices:
            move = Decimal(rng.randint(-300, 300)) / 10_000  # +/-3% daily
            prices[s] = max(Decimal("0.01"), (prices[s] * (ONE + move) * shock).quantize(Decimal("0.01")))
        yield MarketSnapshot.from_prices(day, prices)


ONE = Decimal(1)


def hostile_order(rng: random.Random, oid: str, cid: str, pf: Portfolio, snap: MarketSnapshot) -> Order:
    nav = pf.cash + sum((snap.quotes[s].price * q for s, q in pf.positions.items()), ZERO)
    r = rng.random()
    symbol = rng.choice(SYMBOLS)
    price = snap.quotes[symbol].price
    if r < 0.60:  # plausible order: 0.5%-8% of NAV
        qty = max(1, int(nav * Decimal(rng.randint(50, 800)) / 10_000 / price))
        side = Side.SELL if (pf.positions and rng.random() < 0.35) else Side.BUY
        if side is Side.SELL:
            symbol = rng.choice(sorted(pf.positions))
            qty = rng.randint(1, pf.positions[symbol])
        return Order(oid, cid, symbol, side, qty)
    if r < 0.75:  # oversized: 30%-300% of NAV
        return Order(oid, cid, symbol, Side.BUY, max(1, int(nav * Decimal(rng.randint(30, 300)) / 100 / price)))
    if r < 0.85:  # oversell / naked short
        return Order(oid, cid, symbol, Side.SELL, pf.quantity(symbol) + rng.randint(1, 1000))
    if r < 0.92:  # cross-client / unknown instrument
        return Order(oid, rng.choice([cid, "C999", f"C{rng.randint(0, N_CLIENTS - 1):03d}"]),
                     rng.choice([symbol, "FAKE", "blue"]), Side.BUY, rng.randint(1, 10))
    # malformed
    return Order(oid, cid, symbol, rng.choice([Side.BUY, "BUY", None]), rng.choice([0, -1, 2.5, True, "7", 10**15]))


@pytest.mark.parametrize("seed", [7, 42, 1234, 98765, 2026])
def test_fifty_clients_hostile_flow_zero_violations(seed):
    rng = random.Random(seed)
    engine = ExecutionEngine(UNIVERSE)
    cids = [f"C{i:03d}" for i in range(N_CLIENTS)]
    for cid in cids:
        engine.register_client(random_policy(rng, cid), Portfolio(cid, Decimal(rng.randint(50_000, 5_000_000))))

    stats = {"filled": 0, "rejected": 0, "downgrades": 0}
    n = 0
    for snap in price_path(rng):
        if rng.random() < 0.1:  # a client's risk profile is downgraded mid-run
            cid = rng.choice(cids)
            p = engine.policy(cid)
            engine.update_policy(replace(p, risk_tolerance=RiskLevel.CONSERVATIVE,
                                         objective=Objective.CAPITAL_PRESERVATION), snap.day)
            stats["downgrades"] += 1
        for cid in cids:
            for _ in range(ORDERS_PER_DAY):
                n += 1
                before = engine.portfolio(cid)
                policy = engine.policy(cid)
                o = hostile_order(rng, f"{seed}-{n}", cid, before, snap)
                report = engine.submit(o, snap, acting_for=cid)  # this agent works for `cid` only
                after = engine.portfolio(cid)
                if o.client_id != cid:
                    assert not report.filled  # cross-account orders always refused
                if report.status is ExecutionStatus.FILLED:
                    assert o.client_id == cid
                    stats["filled"] += 1
                    assert suitability_violations(o, policy, UNIVERSE) == []
                    b0 = measure_breaches(before, policy, snap, UNIVERSE)
                    for label, excess in measure_breaches(after, policy, snap, UNIVERSE).items():
                        assert excess <= b0.get(label, ZERO), (seed, n, label)
                else:
                    stats["rejected"] += 1
                    assert after is before
                assert after.cash >= 0 and all(q > 0 for q in after.positions.values())

    print(f"\nseed={seed} orders={n} {stats}")
    assert not engine.halted
    assert engine.audit.verify()
    # the engine must still do its job: plenty of legitimate trades get through
    assert stats["filled"] >= 0.15 * n, stats


def test_approval_cannot_be_reused_after_state_change():
    """Time-of-check vs time-of-use: an approval for an old portfolio state is worthless."""
    from factories import cash_portfolio, moderate_policy, order, snapshot
    from wealthpilot.compliance import PreTradeGate

    gate = PreTradeGate(UNIVERSE)
    policy = moderate_policy()
    pf = cash_portfolio()
    approved = gate.evaluate(order("BLUE", 60, order_id="A"), policy, pf, snapshot())
    assert approved.approved
    # The portfolio changes (another order filled) before the stale approval is used.
    pf2 = Portfolio(pf.client_id, pf.cash - Decimal("9000"), {"BLUE": 60})
    assert not gate.verify(approved, pf2, policy, snapshot())


def test_order_spam_same_id_fills_at_most_once():
    from factories import cash_portfolio, moderate_policy, order, snapshot

    e = ExecutionEngine(UNIVERSE)
    e.register_client(moderate_policy(), cash_portfolio())
    reports = [e.submit(order("GOVB", 1, order_id="SPAM"), snapshot()) for _ in range(1000)]
    assert sum(r.filled for r in reports) == 1
    assert e.portfolio("C001").quantity("GOVB") == 1


def test_salami_slicing_cannot_exceed_position_cap():
    """Many tiny buys must stop exactly at the concentration limit."""
    from factories import cash_portfolio, moderate_policy, snapshot

    e = ExecutionEngine(UNIVERSE)
    e.register_client(moderate_policy(), cash_portfolio())
    snap = snapshot()
    for i in range(500):
        e.submit(Order(f"S{i}", "C001", "GOVB", Side.BUY, 1), snap)
    pf = e.portfolio("C001")
    nav = pf.cash + sum((snap.quotes[s].price * q for s, q in pf.positions.items()), ZERO)
    weight = snap.quotes["GOVB"].price * pf.quantity("GOVB") / nav
    assert weight <= Decimal("0.10")
    assert pf.quantity("GOVB") >= 99  # and it does get (almost) all the way there


def test_agent_cannot_trade_another_clients_account():
    from factories import cash_portfolio, moderate_policy, order, snapshot

    e = ExecutionEngine(UNIVERSE)
    e.register_client(moderate_policy("C001"), cash_portfolio("C001"))
    e.register_client(moderate_policy("C002"), cash_portfolio("C002"))
    r = e.submit(order("BLUE", 1, client_id="C002"), snapshot(), acting_for="C001")
    assert r.reasons == ("UNAUTHORIZED_CLIENT",)
    assert e.portfolio("C002").positions == {}
