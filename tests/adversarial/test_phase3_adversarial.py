"""Phase 3 adversarial scenarios: hostile policy changes, extreme markets, broken data, rogue agents.

In every scenario the independent oracle re-verifies every fill, so "the agents behaved" is
never taken on trust.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal

from wealthpilot.agents import PortfolioManagerAgent
from wealthpilot.compliance import GateConfig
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
    """Default fail-closed gate: zero trade-caused breaches at TRUE prices even with 20% bad quotes.
    The cost (frozen client-days, longer passive breaches) is measured and printed, not hidden."""
    s = _extreme_scenario()
    path, accounts = s.build()
    r = Orchestrator(path, accounts, s.strategy).run()
    c = r.counts
    assert not r.engine.halted and r.engine.audit.verify()
    out = verify_run(path, accounts, r.engine)  # incl. true-price check of every fill
    assert out["fills_checked"] == out["true_price_checked"] == c["filled"] > 0
    assert c["trade_created_breach_client_days"] == c["trade_worsened_breach_client_days"] == 0
    assert c["trade_breach_client_days_system_view"] == 0
    assert true_price_worsenings(path, accounts, r.engine) == []
    assert c["client_days_frozen_unverifiable"] > 0  # the fail-closed rule really engaged
    print(f"\nextreme fail_closed: fills={c['filled']} rejected={c['rejected']} "
          f"frozen={c['client_days_frozen_unverifiable']}/{c['client_days']} passive={c['passive_breach_client_days']} "
          f"longest={c['longest_passive_breach_days']} top={c['top_rejection_reasons']}")


def test_regression_original_two_residual_cases_under_worst_case_band():
    """The two cases from the Phase 3 report, reproduced end to end with the OLD gate mode
    (worst_case_band): C020 day 29 (corrective sell, hidden SMCAP breach) and C046 day 31
    (exit sells, hidden EMEQ breach). The same run under the default fail_closed gate has none."""
    s = _extreme_scenario()
    path, accounts = s.build()
    band = Orchestrator(path, accounts, s.strategy,
                        gate_config=GateConfig(stale_holdings_policy="worst_case_band")).run()
    log = {(e["client"], e["day"], tuple(e["worsened"]), tuple(e["created"])) for e in band.trade_breach_log}
    assert ("C020", 29, ("position SMCAP",), ()) in log
    assert ("C046", 31, ("position EMEQ",), ()) in log
    worse = true_price_worsenings(path, accounts, band.engine)
    assert all(w["hidden"] for w in worse)  # every one was invisible to the system (no fresh quote)
    fc = Orchestrator(path, accounts, s.strategy).run()
    assert fc.trade_breach_log == []
    assert not {(e["client"], e["day"]) for e in fc.trade_breach_log} & {("C020", 29), ("C046", 31)}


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
