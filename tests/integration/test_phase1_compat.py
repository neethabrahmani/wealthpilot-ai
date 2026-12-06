"""Phase 1 x Phase 2 integration: 50 generated clients trade through the full 504-day market.

A simple seeded order flow (mostly sensible orders plus hostile ones) runs through the
unchanged Phase 1 ExecutionEngine. The checks: no unsuitable or non-compliant fill
(re-verified by an oracle), bad market data always rejected, the engine never halts,
and the audit chain verifies.
"""

from __future__ import annotations

import random
import time
from collections import Counter
from decimal import Decimal

import pytest

from wealthpilot.compliance import measure_breaches
from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.config import Scenario
from wealthpilot.domain import ExecutionStatus, Order, Side
from wealthpilot.domain.money import ZERO
from wealthpilot.execution import ExecutionEngine


def _nav(pf, prices):
    return pf.cash + sum((prices[s] * q for s, q in pf.positions.items()), ZERO)


def run_full_horizon(market_seed: int, client_seed: int, flow_seed: int):
    scenario = Scenario.load().with_seeds(market_seed, client_seed)
    t0 = time.perf_counter()
    path, accounts = scenario.build()
    t_build = time.perf_counter() - t0

    engine = ExecutionEngine(path.universe)
    for a in accounts:
        engine.register_client(a.policy, a.initial_portfolio)
    rng = random.Random(flow_seed)
    symbols = sorted(path.universe)
    stats: Counter = Counter()
    reasons: Counter = Counter()
    n = 0
    t1 = time.perf_counter()
    for md in path.days:
        engine.update_universe(path.instruments_on(md.day), md.day)
        uni = engine.universe
        for a in accounts:
            cid = a.client_id
            pf, policy = engine.portfolio(cid), engine.policy(cid)
            nav = _nav(pf, md.true_prices)
            n += 1
            r = rng.random()
            if r < 0.55:  # sensible buy: 1-4% of NAV of a suitable instrument
                sym = rng.choice(a.suitable_symbols)
                qty = max(1, int(nav * Decimal(rng.randint(100, 400)) / 10_000 / md.true_prices[sym]))
                o = Order(f"{cid}-{n}", cid, sym, Side.BUY, qty)
            elif r < 0.80 and pf.positions:  # sensible partial sell
                sym = rng.choice(sorted(pf.positions))
                o = Order(f"{cid}-{n}", cid, sym, Side.SELL, rng.randint(1, pf.positions[sym]))
            else:  # hostile: any symbol, possibly huge
                sym = rng.choice(symbols)
                qty = rng.choice([1, 10, 10_000, 10**7])
                o = Order(f"{cid}-{n}", cid, sym, rng.choice(list(Side)), qty)
            report = engine.submit(o, md.snapshot, acting_for=cid)
            after = engine.portfolio(cid)
            if report.status is ExecutionStatus.FILLED:
                stats["filled"] += 1
                assert suitability_violations(o, policy, uni) == []
                view = engine.valuation_snapshot(md.snapshot)  # feed + engine's last-known-price book
                b0 = measure_breaches(pf, policy, view, uni)
                for label, excess in measure_breaches(after, policy, view, uni).items():
                    assert excess <= b0.get(label, ZERO), (md.day, cid, label)
                if o.side is Side.BUY:  # Decision 1: buys must be safe in the worst case of stale prices
                    band = (Decimal("0.05"), Decimal("0.50"), 0)
                    w0 = measure_breaches(pf, policy, view, uni, stale_band=band)
                    for label, excess in measure_breaches(after, policy, view, uni, stale_band=band).items():
                        assert excess <= w0.get(label, ZERO), (md.day, cid, "worst-case", label)
                q = md.snapshot.quotes[sym]
                assert q.as_of_day == md.day and q.price == md.true_prices[sym]  # filled only at a fresh, true price
            else:
                stats["rejected"] += 1
                assert after is pf
                if sym in md.missing or sym in md.stale or sym in md.halted:
                    assert any(x.startswith("INT_PRICE") for x in report.reasons)
                for x in report.reasons:
                    reasons[x.split(":")[0]] += 1
            assert after.cash >= 0
    t_trade = time.perf_counter() - t1
    return engine, path, accounts, stats, reasons, n, t_build, t_trade


@pytest.mark.parametrize("market_seed, client_seed", [(20261206, 50), (1, 2), (777, 31337)])
def test_full_504_day_horizon_through_phase1_engine(market_seed, client_seed):
    engine, path, accounts, stats, reasons, n, t_build, t_trade = run_full_horizon(market_seed, client_seed, 99)
    assert len(path) == 504 and len(accounts) == 50 and n == 504 * 50
    assert not engine.halted
    assert engine.audit.verify()
    assert stats["filled"] >= 0.25 * n, stats
    assert reasons["INT_PRICE"] > 0  # bad data was actually encountered and refused
    top = dict(reasons.most_common(8))
    print(f"\nmarket_seed={market_seed} client_seed={client_seed} orders={n} {dict(stats)} "
          f"build={t_build:.2f}s trade={t_trade:.2f}s ({n / t_trade:,.0f} orders/s) audit_events={len(engine.audit)}"
          f"\n  top rejection reasons: {top}")
