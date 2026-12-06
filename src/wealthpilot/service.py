"""Run the existing engine on a prepared dataset and check the result the same way the CLI does.

This is the only bridge between the dashboard and the engine. It adds no portfolio, risk,
suitability, compliance or execution logic of its own:

    dataset -> Orchestrator (agents) -> PreTradeGate -> ExecutionEngine -> PostTradeInvariantChecker
            -> AuditTrail -> written to JSONL, re-loaded and re-verified -> safety checks (run.py)
"""

from __future__ import annotations

import dataclasses
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from wealthpilot.clients import ClientAccount
from wealthpilot.compliance import GateConfig
from wealthpilot.config import DEFAULT_SCENARIO, Scenario
from wealthpilot.market import MarketPath
from wealthpilot.run import _verify_audit, safety_failures
from wealthpilot.simulation import Orchestrator, SimulationResult
from wealthpilot.strategy import StrategyConfig

Stage = Callable[[str], None]


@dataclass
class RunOutcome:
    strategy: str
    result: SimulationResult
    audit_verified: bool
    audit_message: str
    audit_jsonl: bytes = field(repr=False)
    safety_failures: list[str]

    @property
    def safe(self) -> bool:
        return not self.safety_failures


@dataclass
class Prepared:
    """Engine inputs plus the facts needed to reproduce them."""
    source: str  # "synthetic" | "uploaded" | "clients_with_synthetic_market"
    path: MarketPath
    accounts: list[ClientAccount]
    strategy: StrategyConfig
    reproduce: dict


def load_sample(scenario_path: Path | str = DEFAULT_SCENARIO, market_seed: int | None = None,
                client_seed: int | None = None) -> Prepared:
    """The default reproducible demonstration: the existing generators, unchanged."""
    scenario = Scenario.load(scenario_path).with_seeds(market_seed, client_seed)
    path, accounts = scenario.build()
    return Prepared("synthetic", path, accounts, scenario.strategy, {
        "scenario": Path(scenario_path).name, "market_seed": scenario.market_seed,
        "client_seed": scenario.client_seed, "clients": len(accounts), "trading_days": len(path),
        "cli": f"make run SEEDS=\"--market-seed {scenario.market_seed} --client-seed {scenario.client_seed}\"",
    })


def run(prepared: Prepared, *, baseline: bool = True, gate_config: GateConfig | None = None,
        on_stage: Stage | None = None) -> list[RunOutcome]:
    """Run the system (and optionally the buy-and-hold baseline) through the unchanged engine."""
    stage = on_stage or (lambda _msg: None)
    gate = gate_config or GateConfig()  # default: fail-closed on stale holdings
    strategies = [prepared.strategy]
    if baseline and prepared.strategy.strategy != "buy_and_hold":
        strategies.append(dataclasses.replace(prepared.strategy, strategy="buy_and_hold"))
    outcomes = []
    for strat in strategies:
        stage(f"Running '{strat.strategy}': {len(prepared.accounts)} clients x {len(prepared.path)} days "
              "(agents -> pre-trade gate -> execution -> post-trade checks)")
        r = Orchestrator(prepared.path, prepared.accounts, strat, gate_config=gate).run()
        stage(f"Verifying the '{strat.strategy}' audit chain (written to JSONL, re-loaded, every hash re-checked)")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / f"audit_{strat.strategy}.jsonl"
            r.engine.audit.to_jsonl(f)
            ok, msg = _verify_audit(r, f)
            data = f.read_bytes()
        outcomes.append(RunOutcome(strat.strategy, r, ok, msg, data, safety_failures(r, ok)))
    stage("Done")
    return outcomes
