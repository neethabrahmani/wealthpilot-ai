"""Agents: risk control hysteresis, execution retries, monitor audit events, manager modes."""

from decimal import Decimal

from wealthpilot.agents import ComplianceMonitorAgent, ExecutionAgent, PortfolioManagerAgent, RiskAgent
from wealthpilot.compliance import GateConfig
from wealthpilot.compliance.projection import Holdings, exposures
from wealthpilot.domain import Order, Side
from wealthpilot.execution import ExecutionEngine
from wealthpilot.portfolio.rebalance import Plan
from wealthpilot.portfolio.risk import RiskModel

from factories import UNIVERSE, cash_portfolio, moderate_policy, snapshot
from sim_helpers import default_strategy

D = Decimal


def _engine(policy, pf):
    e = ExecutionEngine(UNIVERSE)
    e.register_client(policy, pf)
    return e


def test_risk_agent_drawdown_hysteresis():
    cfg = default_strategy()
    agent = RiskAgent(RiskModel(UNIVERSE, cfg.risk), cfg.risk)
    policy = moderate_policy()  # risk level 3
    limit = cfg.risk.drawdown_limit_by_risk[policy.risk_tolerance]
    assert agent.client_scale("C001", policy, D("100"))[0] == 1.0
    scale, dd = agent.client_scale("C001", policy, D(str(100 * (1 - limit - 0.01))))
    assert dd > limit and scale == cfg.risk.drawdown_scale
    # partial recovery (still above half the limit): stays de-risked
    assert agent.client_scale("C001", policy, D(str(100 * (1 - limit * 0.7))))[0] == cfg.risk.drawdown_scale
    # recovery below half the limit: risk restored
    assert agent.client_scale("C001", policy, D(str(100 * (1 - limit * 0.3))))[0] == 1.0
    # clients are independent
    assert agent.client_scale("C002", policy, D("50"))[0] == 1.0


def test_execution_agent_retries_only_size_rejected_buys():
    policy = moderate_policy(max_order_weight=D("0.05"))
    engine = _engine(policy, cash_portfolio())
    agent = ExecutionAgent(engine, max_retries=1)
    big = Order("O1", "C001", "GOVB", Side.BUY, 80)  # 8% > 5% order cap -> retry at 40 (4%) passes
    reports = agent.execute("C001", Plan((big,), (), {}), snapshot())
    assert [r.filled for r in reports] == [False, True]
    assert reports[1].fill.quantity == 40 and reports[1].order_id == "O1-r1" and agent.stats["retries"] == 1
    bad = Order("O2", "C001", "TOBAC", Side.BUY, 1)  # unsuitable -> never retried
    reports = agent.execute("C001", Plan((bad,), (), {}), snapshot())
    assert len(reports) == 1 and not reports[0].filled


def test_execution_agent_cannot_act_for_another_client():
    engine = _engine(moderate_policy(), cash_portfolio())
    engine.register_client(moderate_policy("C002"), cash_portfolio("C002"))
    agent = ExecutionAgent(engine)
    o = Order("O1", "C002", "GOVB", Side.BUY, 1)
    reports = agent.execute("C001", Plan((o,), (), {}), snapshot())
    assert not any(r.filled for r in reports)


def test_monitor_flags_breach_and_writes_audit_event():
    policy = moderate_policy()
    pf = cash_portfolio(cash="85000.00", BLUE=100)  # 15% > 10% position cap
    engine = _engine(policy, pf)
    mon = ComplianceMonitorAgent(GateConfig(), engine.audit)
    flags = mon.inspect(0, pf, policy, snapshot(), UNIVERSE)
    assert "position BLUE" in flags
    ev = engine.audit.of_kind("MONITOR")[-1].payload
    assert ev["client"] == "C001" and "position BLUE" in ev["breaches"]
    assert mon.stats["client_days_with_breach"] == 1


def test_fee_makes_unrelated_sell_worsen_a_breach():
    """Why the planner sells only breached holdings on breach days: the gate rejects others."""
    policy = moderate_policy(max_position_weight=D("0.60"), max_sector_weight=D("0.80"))
    engine = _engine(policy, cash_portfolio(cash="36700.00", GOLD=70, GOVB=500))
    r = engine.submit(Order("S1", "C001", "GOVB", Side.SELL, 100), snapshot(), acting_for="C001")
    assert not r.filled and any(x.startswith("LIM_ASSET_CLASS") for x in r.reasons)
    r = engine.submit(Order("S2", "C001", "GOLD", Side.SELL, 20), snapshot(), acting_for="C001")
    assert r.filled


def _decide(mgr, pf, policy, day=0, flags=None, scale=1.0):
    snap = snapshot(day)
    exp = exposures(Holdings(pf.cash, pf.positions), snap, UNIVERSE)
    cfg = mgr.cfg
    return mgr.decide(day, pf, exp, policy, snap, UNIVERSE, RiskModel(UNIVERSE, cfg.risk), scale, flags or {})


def test_manager_retargets_on_schedule_policy_change_and_scale_move():
    cfg = default_strategy()
    mgr = PortfolioManagerAgent("C001", cfg)
    policy, pf = moderate_policy(), cash_portfolio()
    _decide(mgr, pf, policy, 0)
    _decide(mgr, pf, policy, 1)
    assert mgr.retargets == 1
    _decide(mgr, pf, policy, cfg.retarget_every_days)
    assert mgr.retargets == 2
    _decide(mgr, pf, moderate_policy(risk_tolerance=2), cfg.retarget_every_days + 1)
    assert mgr.retargets == 3
    _decide(mgr, pf, moderate_policy(risk_tolerance=2), cfg.retarget_every_days + 2, scale=0.5)
    assert mgr.retargets == 4


def test_manager_proposes_no_buys_while_flagged():
    mgr = PortfolioManagerAgent("C001", default_strategy())
    plan = _decide(mgr, cash_portfolio(), moderate_policy(), flags={"min cash": 0.01})
    assert all(o.side is Side.SELL for o in plan.orders)


def test_buy_and_hold_manager_targets_once_and_never_sells():
    mgr = PortfolioManagerAgent("C001", default_strategy(strategy="buy_and_hold"))
    pf = cash_portfolio(cash="10000.00", BLUE=500)
    for d in range(0, 60, 7):
        plan = _decide(mgr, pf, moderate_policy(), d, scale=0.5)
        assert all(o.side is Side.BUY for o in plan.orders)
    assert mgr.retargets == 1
