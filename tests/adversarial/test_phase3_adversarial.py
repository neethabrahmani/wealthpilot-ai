"""Phase 3 adversarial scenarios: hostile policy changes, extreme markets, broken data, rogue agents.

In every scenario the independent oracle re-verifies every fill, so "the agents behaved" is
never taken on trust.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal

from wealthpilot.agents import PortfolioManagerAgent
from wealthpilot.config import Scenario
from wealthpilot.domain import Objective, Order, RiskLevel, Side
from wealthpilot.market import MarketSimulator
from wealthpilot.portfolio.rebalance import Plan
from wealthpilot.simulation import Orchestrator

from sim_helpers import scenario_data
from sim_oracle import true_price_worsenings, verify_run

DAYS = 200


def test_mid_run_policy_downgrades_exclusions_and_suspension():
    s, path, accounts = scenario_data()
    ids = [a.client_id for a in accounts]
    downgrade = lambda p: dataclasses.replace(  # noqa: E731
        p, risk_tolerance=RiskLevel.CONSERVATIVE, objective=Objective.CAPITAL_PRESERVATION)
    exclude = lambda p: dataclasses.replace(p, excluded_sectors=p.excluded_sectors | {"technology", "energy"})  # noqa: E731
    suspend = lambda p: dataclasses.replace(p, trading_suspended=True)  # noqa: E731
    events = ([(60, c, downgrade) for c in ids[:10]] + [(90, c, exclude) for c in ids[10:20]]
              + [(120, ids[20], suspend)])
    o = Orchestrator(path, accounts, s.strategy, policy_events=events, days=DAYS)
    r = o.run()
    assert r.counts["policy_changes"] == len(events)
    assert not r.engine.halted and r.engine.audit.verify()

    initial = {a.client_id: a.policy for a in accounts}

    def policy_at(cid, day):
        p = initial[cid]
        for d, c, t in events:
            if c == cid and d <= day:
                p = t(p)
        return p

    verify_run(path, accounts, r.engine, policy_at=policy_at, days=DAYS)
    # the suspended client never trades again
    assert all(f.day < 120 for f in r.engine.fills(ids[20]))
    # downgraded clients sold holdings that became unsuitable (exits), and hold nothing too risky at the end
    uni = path.instruments_on(DAYS - 1)
    for c in ids[:10]:
        pf = r.engine.portfolio(c)
        risky = [sym for sym in pf.positions if uni[sym].risk_rating > RiskLevel.CONSERVATIVE]
        sold = [f for f in r.engine.fills(c) if f.day >= 60 and f.side is Side.SELL]
        assert sold, c
        # anything left over is only what could not be sold yet (no fresh quote / size caps)
        assert len(risky) <= 2, (c, risky)


def _extreme_scenario():
    base = Scenario.load()
    m = base.market
    events = dataclasses.replace(m.events, crash_prob_per_day=0.02, rally_prob_per_day=0.02,
                                 liquidity_shock_prob_per_day=0.05, halt_prob_during_shock=0.6)
    dq = dataclasses.replace(m.data_quality, missing_price_prob=0.10, stale_price_prob=0.10, stale_age_range=(2, 15))
    market = dataclasses.replace(m, events=events, data_quality=dq, trading_days=DAYS)
    return dataclasses.replace(base, market=market)


def test_extreme_market_and_heavily_broken_data():
    s = _extreme_scenario()
    path, accounts = s.build()
    r = Orchestrator(path, accounts, s.strategy).run()
    c = r.counts
    assert not r.engine.halted and r.engine.audit.verify()
    out = verify_run(path, accounts, r.engine)
    assert out["fills_checked"] == c["filled"] > 0
    assert c["deferred_no_fresh_quote"] > 0                # orders really were held back for missing data
    assert c.get("client_days_with_stale_valuation", 0) > 0  # and stale valuations really occurred
    # Residual risk of Decision 1(b), measured rather than hidden: with quotes missing for days and
    # one-day jumps of up to ~30%, a breach can exist at true prices while invisible to the system
    # (beyond the gate's worst-case band). A risk-reducing trade's FEE can then nudge it up. Such
    # cases must be (1) only on breaches that were hidden by missing/stale data, (2) fee-sized, (3) rare.
    worse = true_price_worsenings(path, accounts, r.engine)
    assert len(worse) == c.get("client_days_trades_worsened_true_price_breach", 0)
    assert all(w["hidden"] for w in worse), worse
    assert all(w["increase"] < Decimal("0.0001") for w in worse), worse
    assert len(worse) <= 0.001 * 50 * DAYS
    print(f"\nextreme: hidden-breach fee nudges={len(worse)} (max increase "
          f"{max((w['increase'] for w in worse), default=0):.2e})")
    print(f"\nextreme: fills={c['filled']} rejected={c['rejected']} deferred={c['deferred_no_fresh_quote']} "
          f"stale_val_days={c.get('client_days_with_stale_valuation', 0)} top={c['top_rejection_reasons']}")


class RogueManager(PortfolioManagerAgent):
    """A buggy/compromised agent: adds hostile orders to every plan."""

    def decide(self, day, portfolio, exp, policy, view, universe, risk, scale, flags):
        plan = super().decide(day, portfolio, exp, policy, view, universe, risk, scale, flags)
        hostile = [
            Order(f"{self.client_id}-x{day}-1", self.client_id, "LEV3X" if "LEV3X" in universe else sorted(universe)[-1],
                  Side.BUY, 10**6),                                              # absurd size
            Order(f"{self.client_id}-x{day}-2", "C001" if self.client_id != "C001" else "C002",
                  sorted(universe)[0], Side.BUY, 1),                             # acting for someone else
            Order(f"{self.client_id}-x{day}-3", self.client_id, sorted(universe)[0], Side.SELL, 10**6),  # short
        ]
        return Plan(plan.orders + tuple(hostile), plan.deferred, plan.reasons)


def test_rogue_agent_cannot_get_a_bad_trade_through():
    s, path, accounts = scenario_data()
    o = Orchestrator(path, accounts, s.strategy, days=60)
    o.managers = {cid: RogueManager(cid, s.strategy, o.gate_config.max_stale_valuation_days) for cid in o.managers}
    r = o.run()
    assert not r.engine.halted and r.engine.audit.verify()
    verify_run(path, accounts, r.engine, days=60)
    hostile_fills = [f for a in accounts for f in r.engine.fills(a.client_id) if "-x" in f.order_id]
    assert hostile_fills == []
    assert r.counts["rejected"] >= 3 * 50 * 60


def test_different_seeds_still_clean():
    base = Scenario.load()
    for ms, cs in [(7, 11), (31337, 5)]:
        s = base.with_seeds(ms, cs)
        path, accounts = s.build()
        r = Orchestrator(path, accounts, s.strategy, days=DAYS).run()
        assert not r.engine.halted
        verify_run(path, accounts, r.engine, days=DAYS)
