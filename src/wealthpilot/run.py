"""Command-line entry point: run the full simulation and write a report.

    python -m wealthpilot.run                       # default scenario, adaptive + baseline
    python -m wealthpilot.run --scenario path.json --out out --no-baseline

Writes ``<out>/report.json`` (counts, metrics, per-client results) and
``<out>/audit_<strategy>.jsonl`` (the hash-chained audit trail), then re-loads the audit file
to prove it verifies. Exit code 1 if the engine halted, the audit chain does not verify, or any
trade created or worsened a breach measured at true prices.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from wealthpilot.audit import AuditTrail
from wealthpilot.compliance import GateConfig
from wealthpilot.compliance.rules import STALE_HOLDINGS_POLICIES
from wealthpilot.config import DEFAULT_SCENARIO, Scenario
from wealthpilot.market.config import ConfigError
from wealthpilot.simulation import Orchestrator, SimulationResult

HEADLINE = ["ann_return", "ann_vol", "sharpe", "max_drawdown", "turnover", "avg_cash_weight", "vol_to_budget"]


def _section(r: SimulationResult) -> dict:
    c = r.counts
    return {
        "strategy": r.strategy,
        "runtime_seconds": round(r.runtime_seconds, 2),
        "counts": c,
        "summary": r.summary,
        "per_client": r.per_client,
    }


def run(scenario_path: Path, out: Path, baseline: bool = True, stale_policy: str | None = None) -> int:
    scenario = Scenario.load(scenario_path)
    if scenario.strategy is None:
        raise ConfigError("scenario has no strategy_config")
    path, accounts = scenario.build()
    out.mkdir(parents=True, exist_ok=True)
    strategies = [scenario.strategy]
    if baseline and scenario.strategy.strategy != "buy_and_hold":
        strategies.append(dataclasses.replace(scenario.strategy, strategy="buy_and_hold"))

    report = {"scenario": str(scenario_path), "market_seed": scenario.market_seed,
              "client_seed": scenario.client_seed, "clients": len(accounts), "days": len(path), "runs": []}
    ok = True
    for strat in strategies:
        gate = GateConfig() if stale_policy is None else GateConfig(stale_holdings_policy=stale_policy)
        r = Orchestrator(path, accounts, strat, gate_config=gate).run()
        audit_file = out / f"audit_{strat.strategy}.jsonl"
        r.engine.audit.to_jsonl(audit_file)
        AuditTrail.from_jsonl(audit_file)  # raises if the persisted chain does not verify
        section = _section(r)
        section["trade_breach_events"] = r.trade_breach_log
        report["runs"].append(section)
        ok &= (r.counts["trade_created_breach_client_days"] + r.counts["trade_worsened_breach_client_days"]) == 0
        ok &= not r.engine.halted
        c, med = r.counts, r.summary["all_clients"]
        print(f"[{strat.strategy}] {len(accounts)} clients x {len(path)} days in {r.runtime_seconds:.1f}s")
        print(f"  fills={c.get('filled', 0)} rejections={c.get('rejected', 0)} retries={c.get('retries', 0)} "
              f"engine_halted={bool(c['engine_halted'])} audit_events={c['audit_events']} (verified)")
        print(f"  breaches at TRUE prices over {c['client_days']} client-days "
              f"(stale_holdings_policy={c['stale_holdings_policy']}):")
        print(f"    passive, market-driven (over a cap at start of day): {c['passive_breach_client_days']} "
              f"({c['clients_with_passive_breach']} clients, longest episode {c['longest_passive_breach_days']} days)")
        print(f"    created by trades: {c['trade_created_breach_client_days']}   "
              f"worsened by trades: {c['trade_worsened_breach_client_days']}   "
              f"(at the system's own valuation: {c['trade_breach_client_days_system_view']})")
        print(f"  client-days frozen because a holding had no fresh price: {c['client_days_frozen_unverifiable']}")
        print("  median per client: " + ", ".join(f"{k}={med[k]['median']:.4f}" for k in HEADLINE))
        print(f"  top rejection reasons: {c.get('top_rejection_reasons', {})}")
    with open(out / "report.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True, default=str)
    print(f"report: {out / 'report.json'}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="WealthPilot: autonomous portfolio management simulation")
    ap.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    ap.add_argument("--out", type=Path, default=Path("out"))
    ap.add_argument("--no-baseline", action="store_true", help="skip the buy-and-hold comparison run")
    ap.add_argument("--stale-policy", choices=STALE_HOLDINGS_POLICIES, default=None,
                    help="gate behaviour while a holding has no fresh price (default: fail_closed)")
    args = ap.parse_args(argv)
    try:
        return run(args.scenario, args.out, baseline=not args.no_baseline, stale_policy=args.stale_policy)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
