"""Command-line entry point: run the full simulation and write a report.

    python -m wealthpilot.run                       # default scenario, adaptive + baseline
    python -m wealthpilot.run --scenario path.json --out out --no-baseline

Writes ``<out>/report.json`` (counts, metrics, per-client results) and
``<out>/audit_<strategy>.jsonl`` (the hash-chained audit trail), then re-loads the audit file
to prove it verifies. Exit code 1 if the engine halted or the audit chain does not verify.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from wealthpilot.audit import AuditTrail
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


def run(scenario_path: Path, out: Path, baseline: bool = True) -> int:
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
        r = Orchestrator(path, accounts, strat).run()
        audit_file = out / f"audit_{strat.strategy}.jsonl"
        r.engine.audit.to_jsonl(audit_file)
        AuditTrail.from_jsonl(audit_file)  # raises if the persisted chain does not verify
        report["runs"].append(_section(r))
        ok &= not r.engine.halted
        c, med = r.counts, r.summary["all_clients"]
        print(f"[{strat.strategy}] {len(accounts)} clients x {len(path)} days in {r.runtime_seconds:.1f}s")
        print(f"  fills={c.get('filled', 0)} rejections={c.get('rejected', 0)} retries={c.get('retries', 0)} "
              f"engine_halted={bool(c['engine_halted'])} audit_events={c['audit_events']} (verified)")
        breach = c.get("monitor_client_days_with_breach", c.get("baseline_client_days_with_breach", 0))
        print(f"  client-days with a (market-driven) limit breach: {breach} of {len(accounts) * len(path)}")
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
    args = ap.parse_args(argv)
    try:
        return run(args.scenario, args.out, baseline=not args.no_baseline)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
