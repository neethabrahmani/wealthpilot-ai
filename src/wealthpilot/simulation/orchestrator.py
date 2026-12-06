"""Multi-agent orchestrator: runs every client through every simulated day.

Daily cycle (deterministic: clients in sorted id order, no randomness in any agent):

  1. ExecutionEngine.update_universe(today's instruments)   (liquidity shocks)
  2. MarketDataAgent: observe the published feed -> valuation view; RiskModel learns from fresh quotes
  3. scheduled policy changes, if any (e.g. a client's risk profile is downgraded)
  4. for each client:
       a. value the portfolio (fresh price, else last-known price flagged stale)
       b. RiskAgent: market stress x drawdown control -> risk scale
       c. ComplianceMonitorAgent: point and worst-case breaches -> flags (+ audit)
       d. PortfolioManagerAgent: targets -> order plan (sells first)
       e. ExecutionAgent: submit through gate + post-trade checker (retry smaller once)
  5. end of day: record NAV at TRUE prices for metrics only; check whether any fill made a
     breach worse at true prices (a measure of how good stale-price valuation was)
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Mapping

from wealthpilot.agents import (
    ComplianceMonitorAgent, ExecutionAgent, MarketDataAgent, PortfolioManagerAgent, RiskAgent,
)
from wealthpilot.clients import ClientAccount
from wealthpilot.compliance import GateConfig, PreTradeGate, measure_breaches
from wealthpilot.compliance.projection import ValuationError, exposures
from wealthpilot.domain import ClientPolicy, MarketSnapshot, Portfolio
from wealthpilot.execution import ExecutionEngine
from wealthpilot.market import MarketPath
from wealthpilot.portfolio.allocation import risk_budget
from wealthpilot.portfolio.risk import RiskModel
from wealthpilot.strategy.config import StrategyConfig

from .metrics import ClientSeries, client_metrics, summarise, true_nav

PolicyEvent = tuple[int, str, Callable[[ClientPolicy], ClientPolicy]]  # (day, client_id, transform)


@dataclass
class SimulationResult:
    strategy: str
    engine: ExecutionEngine
    per_client: dict[str, dict]
    summary: dict
    counts: dict
    runtime_seconds: float
    series: dict[str, ClientSeries] = field(repr=False, default_factory=dict)
    market_states: list[str] = field(repr=False, default_factory=list)


class Orchestrator:
    def __init__(self, path: MarketPath, accounts: list[ClientAccount], strategy: StrategyConfig,
                 gate_config: GateConfig | None = None, policy_events: list[PolicyEvent] | None = None,
                 days: int | None = None):
        self.path = path
        self.accounts = sorted(accounts, key=lambda a: a.client_id)
        self.cfg = strategy
        self.gate_config = gate_config or GateConfig()
        self.policy_events = sorted(policy_events or [], key=lambda e: (e[0], e[1]))
        self.days = len(path) if days is None else min(days, len(path))

        universe = path.universe
        self.engine = ExecutionEngine(universe, gate=PreTradeGate(universe, self.gate_config))
        for a in self.accounts:
            self.engine.register_client(a.policy, a.initial_portfolio)
        self.risk_model = RiskModel(universe, strategy.risk)
        self.market_agent = MarketDataAgent(self.engine, self.risk_model)
        self.risk_agent = RiskAgent(self.risk_model, strategy.risk)
        self.monitor = ComplianceMonitorAgent(self.gate_config, self.engine.audit)
        self.executor = ExecutionAgent(self.engine, strategy.max_retries)
        self.managers = {a.client_id: PortfolioManagerAgent(a.client_id, strategy,
                                                            self.gate_config.max_stale_valuation_days)
                         for a in self.accounts}

    def run(self) -> SimulationResult:
        t0 = time.perf_counter()
        series = {a.client_id: ClientSeries() for a in self.accounts}
        counts: Counter = Counter()
        events = list(self.policy_events)
        for md in self.path.days[: self.days]:
            day = md.day
            universe = self.path.instruments_on(day)
            self.engine.update_universe(universe, day)
            view = self.market_agent.on_day(md.snapshot)
            while events and events[0][0] <= day:
                _, cid, transform = events.pop(0)
                self.engine.update_policy(transform(self.engine.policy(cid)), day)
                counts["policy_changes"] += 1
            true_snap = MarketSnapshot(day, {s: _q(p, day) for s, p in md.true_prices.items()})

            for a in self.accounts:
                cid = a.client_id
                pf, policy = self.engine.portfolio(cid), self.engine.policy(cid)
                try:
                    exp = exposures(_holdings(pf), view, universe, self.gate_config.max_price_staleness_days)
                except ValuationError:
                    counts["client_days_unvaluable"] += 1
                    continue
                if exp.stale:
                    counts["client_days_with_stale_valuation"] += 1
                scale, _ = self.risk_agent.client_scale(cid, policy, exp.nav)
                if self.cfg.strategy == "buy_and_hold":
                    flags: Mapping[str, float] = {}
                else:
                    flags = self.monitor.inspect(day, pf, policy, view, universe)
                plan = self.managers[cid].decide(day, pf, exp, policy, view, universe, self.risk_model, scale, flags)
                counts["orders_proposed"] += len(plan.orders)
                counts["deferred_no_fresh_quote"] += len(plan.deferred)
                for r in self.executor.execute(cid, plan, md.snapshot):
                    if r.filled:
                        f = r.fill
                        series[cid].traded_notional += float(f.notional)
                        series[cid].fees += float(f.fee)
                        series[cid].fills += 1
                    else:
                        series[cid].rejections += 1
                after = self.engine.portfolio(cid)
                if after is not pf:  # did today's fills worsen any limit measured at TRUE prices?
                    b0 = measure_breaches(pf, policy, true_snap, universe)
                    b1 = measure_breaches(after, policy, true_snap, universe)
                    if any(v > b0.get(k, Decimal(0)) for k, v in b1.items()):
                        counts["client_days_trades_worsened_true_price_breach"] += 1

            for a in self.accounts:  # end of day: measurement at true prices
                pf = self.engine.portfolio(a.client_id)
                nav = true_nav(pf, md.true_prices)
                series[a.client_id].nav.append(float(nav))
                series[a.client_id].cash_weight.append(float(pf.cash / nav) if nav > 0 else 0.0)
                if self.cfg.strategy == "buy_and_hold":  # measure breach-days for the baseline too
                    if measure_breaches(pf, self.engine.policy(a.client_id), view, universe):
                        counts["baseline_client_days_with_breach"] += 1
            self.risk_agent.end_of_day()

        per_client = {
            cid: client_metrics(s, self.cfg.risk_free_rate, risk_budget(self.engine.policy(cid), self.cfg))
            for cid, s in series.items()
        }
        archetype = {a.client_id: a.archetype for a in self.accounts}
        counts.update(self.executor.stats)
        counts.update({f"monitor_{k}": v for k, v in self.monitor.stats.items()})
        counts["engine_halted"] = int(self.engine.halted)
        counts["audit_events"] = len(self.engine.audit)
        counts["market_state_days"] = dict(Counter(self.risk_agent.state_log))
        counts["top_rejection_reasons"] = dict(self.executor.rejections.most_common(10))
        return SimulationResult(self.cfg.strategy, self.engine, per_client, summarise(per_client, archetype),
                                dict(counts), time.perf_counter() - t0, series, list(self.risk_agent.state_log))


def _q(price: Decimal, day: int):
    from wealthpilot.domain import PriceQuote
    return PriceQuote(price, day)


def _holdings(pf: Portfolio):
    from wealthpilot.compliance.projection import Holdings
    return Holdings(pf.cash, pf.positions)
