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
  5. end of day: record NAV at TRUE prices for metrics only

Breach accounting (identical for every strategy, measured at TRUE prices the agents never see):
  * passive (market-driven): a limit is over its cap at the START of the client-day, before any
    of that day's trades. Prices moved; no trade did it (every earlier trade is checked below).
  * trade-created / trade-worsened: the client's fills that day left some limit further over its
    cap than it was just before them. Also measured at the system's own valuation view, where
    the gate makes it impossible; at true prices it is the honest end-to-end check.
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
    trade_breach_log: list[dict] = field(repr=False, default_factory=list)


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
        self.trade_breach_log: list[dict] = []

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
                                                            self.gate_config.max_stale_valuation_days,
                                                            self.gate_config.stale_holdings_policy)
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
                start_true = measure_breaches(pf, policy, true_snap, universe)
                ser = series[cid]
                if start_true:
                    counts["passive_breach_client_days"] += 1
                    ser.passive_breach_days += 1
                    ser.passive_streak += 1
                    ser.longest_passive_breach = max(ser.longest_passive_breach, ser.passive_streak)
                else:
                    ser.passive_streak = 0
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
                if plan.frozen:
                    counts["client_days_frozen_unverifiable"] += 1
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
                if after is not pf:  # did today's fills create or worsen any breach?
                    end_true = measure_breaches(after, policy, true_snap, universe)
                    created = [k for k, v in end_true.items() if v > 0 and start_true.get(k, Decimal(0)) == 0]
                    worsened = [k for k, v in end_true.items() if 0 < start_true.get(k, Decimal(0)) < v]
                    if created:
                        counts["trade_created_breach_client_days"] += 1
                    if worsened:
                        counts["trade_worsened_breach_client_days"] += 1
                    if created or worsened:
                        series[cid].trade_breach_days += 1
                        self.trade_breach_log.append({"client": cid, "day": day, "created": created,
                                                      "worsened": worsened})
                    v0 = measure_breaches(pf, policy, view, universe)
                    v1 = measure_breaches(after, policy, view, universe)
                    if any(v > v0.get(k, Decimal(0)) for k, v in v1.items()):
                        counts["trade_breach_client_days_system_view"] += 1

            for a in self.accounts:  # end of day: measurement at true prices
                pf = self.engine.portfolio(a.client_id)
                nav = true_nav(pf, md.true_prices)
                series[a.client_id].nav.append(float(nav))
                series[a.client_id].cash_weight.append(float(pf.cash / nav) if nav > 0 else 0.0)
            self.risk_agent.end_of_day()

        per_client = {
            cid: client_metrics(s, self.cfg.risk_free_rate, risk_budget(self.engine.policy(cid), self.cfg))
            for cid, s in series.items()
        }
        archetype = {a.client_id: a.archetype for a in self.accounts}
        counts.update(self.executor.stats)
        counts.update({f"monitor_{k}": v for k, v in self.monitor.stats.items()})
        for k in ("passive_breach_client_days", "trade_created_breach_client_days",
                  "trade_worsened_breach_client_days", "trade_breach_client_days_system_view",
                  "client_days_frozen_unverifiable", "client_days_with_stale_valuation"):
            counts.setdefault(k, 0)
        counts["client_days"] = len(self.accounts) * self.days
        counts["longest_passive_breach_days"] = max((s.longest_passive_breach for s in series.values()), default=0)
        counts["clients_with_passive_breach"] = sum(1 for s in series.values() if s.passive_breach_days)
        counts["stale_holdings_policy"] = self.gate_config.stale_holdings_policy
        counts["engine_halted"] = int(self.engine.halted)
        counts["audit_events"] = len(self.engine.audit)
        counts["market_state_days"] = dict(Counter(self.risk_agent.state_log))
        counts["top_rejection_reasons"] = dict(self.executor.rejections.most_common(10))
        return SimulationResult(self.cfg.strategy, self.engine, per_client, summarise(per_client, archetype),
                                dict(counts), time.perf_counter() - t0, series, list(self.risk_agent.state_log),
                                list(self.trade_breach_log))


def _q(price: Decimal, day: int):
    from wealthpilot.domain import PriceQuote
    return PriceQuote(price, day)


def _holdings(pf: Portfolio):
    from wealthpilot.compliance.projection import Holdings
    return Holdings(pf.cash, pf.positions)
