"""Command-line entry point (what ``make run`` and the Docker image execute).

    python -m wealthpilot.run                                 # default scenario: system + baseline
    python -m wealthpilot.run --market-seed 7 --client-seed 11 --out out/seed7
    python -m wealthpilot.run --scenario my_scenario.json --no-baseline

For every strategy run it writes ``<out>/audit_<strategy>.jsonl`` (the SHA-256 hash-chained audit
trail), then RE-LOADS that file and re-verifies the whole chain from disk. It finally writes
``<out>/report.json`` (counts, breach metrics, performance metrics, per-client results).

Exit codes (stable, documented in README.md):
    0  success: no halt, audit verified, no trade created or worsened a breach (true prices)
    1  SAFETY FAILURE: the engine halted on an invariant violation, the audit chain did not verify,
       or a trade created/worsened a compliance breach. The reason is printed to stderr.
    2  bad input: missing/invalid scenario or configuration file. The reason is printed to stderr.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import platform
import sys
import time
from pathlib import Path

from wealthpilot.audit import AuditIntegrityError, AuditTrail
from wealthpilot.compliance import GateConfig
from wealthpilot.compliance.rules import STALE_HOLDINGS_POLICIES
from wealthpilot.config import DEFAULT_SCENARIO, Scenario
from wealthpilot.market.config import ConfigError
from wealthpilot.simulation import Orchestrator, SimulationResult

EXIT_OK, EXIT_SAFETY, EXIT_INPUT = 0, 1, 2
HEADLINE = ["ann_return", "ann_vol", "sharpe", "max_drawdown", "turnover", "avg_cash_weight", "vol_to_budget"]


def safety_failures(r: SimulationResult, audit_ok: bool) -> list[str]:
    """Every reason this run must not be trusted (empty list = safe)."""
    c = r.counts
    problems = []
    if r.engine.halted:
        why = [e.payload.get("violations") for e in r.engine.audit.of_kind("INVARIANT_VIOLATION")]
        problems.append(f"engine halted on a post-trade invariant violation: {why[:1]}")
    if not audit_ok:
        problems.append("audit chain failed verification after being written to disk")
    if c["trade_created_breach_client_days"]:
        problems.append(f"trades CREATED a compliance breach on {c['trade_created_breach_client_days']} client-days")
    if c["trade_worsened_breach_client_days"]:
        problems.append(f"trades WORSENED a compliance breach on {c['trade_worsened_breach_client_days']} client-days")
    if c["trade_breach_client_days_system_view"]:
        problems.append(f"trades breached limits at the system's own valuation on "
                        f"{c['trade_breach_client_days_system_view']} client-days")
    return problems


def _verify_audit(r: SimulationResult, audit_file: Path) -> tuple[bool, str]:
    try:
        loaded = AuditTrail.from_jsonl(audit_file)  # re-verifies every hash link from disk
    except AuditIntegrityError as exc:
        return False, f"FAILED: {exc}"
    if loaded.head != r.engine.audit.head or len(loaded) != len(r.engine.audit):
        return False, "FAILED: file differs from the in-memory trail"
    return True, f"verified ({len(loaded)} events, head {loaded.head[:16]}...)"


def _print_run(r: SimulationResult, clients: int, days: int, audit_msg: str) -> None:
    c, med = r.counts, r.summary["all_clients"]
    print(f"[{r.strategy}] {clients} clients x {days} days in {r.runtime_seconds:.1f}s")
    print(f"  orders: filled={c.get('filled', 0)} rejected={c.get('rejected', 0)} retries={c.get('retries', 0)} "
          f"engine_halted={bool(c['engine_halted'])}")
    print(f"  audit chain: {audit_msg}")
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


def run(scenario_path: Path, out: Path, baseline: bool = True, stale_policy: str | None = None,
        market_seed: int | None = None, client_seed: int | None = None) -> int:
    t0 = time.perf_counter()
    try:  # everything that depends on user-supplied files: any failure here is an INPUT error
        scenario = Scenario.load(scenario_path).with_seeds(market_seed, client_seed)
        if scenario.strategy is None:
            raise ConfigError("scenario has no strategy_config")
        gate = GateConfig() if stale_policy is None else GateConfig(stale_holdings_policy=stale_policy)
        path, accounts = scenario.build()
    except ConfigError:
        raise
    except (OSError, json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        raise ConfigError(f"{type(exc).__name__}: {exc}") from exc
    try:  # fail fast, with a clear message, if the output directory is not writable
        out.mkdir(parents=True, exist_ok=True)
        probe = out / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ConfigError(f"output directory {out} is not writable ({exc}); choose another --out "
                          f"or, in Docker, pass --user \"$(id -u):$(id -g)\"") from exc
    strategies = [scenario.strategy]
    if baseline and scenario.strategy.strategy != "buy_and_hold":
        strategies.append(dataclasses.replace(scenario.strategy, strategy="buy_and_hold"))

    report = {
        "scenario": scenario_path.name, "market_seed": scenario.market_seed, "client_seed": scenario.client_seed,
        "clients": len(accounts), "days": len(path), "stale_holdings_policy": gate.stale_holdings_policy,
        "environment": {"python": platform.python_version(), "implementation": platform.python_implementation(),
                        "machine": platform.machine()},
        "runs": [],
    }
    print(f"WealthPilot: scenario={scenario_path.name} market_seed={scenario.market_seed} "
          f"client_seed={scenario.client_seed} clients={len(accounts)} days={len(path)} "
          f"python={platform.python_version()}")
    failures: list[str] = []
    for strat in strategies:
        r = Orchestrator(path, accounts, strat, gate_config=gate).run()
        audit_file = out / f"audit_{strat.strategy}.jsonl"
        r.engine.audit.to_jsonl(audit_file)
        audit_ok, audit_msg = _verify_audit(r, audit_file)
        problems = safety_failures(r, audit_ok)
        failures += [f"[{strat.strategy}] {p}" for p in problems]
        report["runs"].append({
            "strategy": r.strategy,
            "runtime_seconds": round(r.runtime_seconds, 2),
            "audit": {"file": audit_file.name, "events": len(r.engine.audit), "head_sha256": r.engine.audit.head,
                      "verified": audit_ok},
            "safety_failures": problems,
            "counts": r.counts,
            "summary": r.summary,
            "per_client": r.per_client,
            "trade_breach_events": r.trade_breach_log,
        })
        _print_run(r, len(accounts), len(path), audit_msg)
    report["total_runtime_seconds"] = round(time.perf_counter() - t0, 2)
    report["status"] = "ok" if not failures else "safety_failure"
    with open(out / "report.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2, sort_keys=True, default=str)
    print(f"report: {out / 'report.json'}   total wall-clock: {report['total_runtime_seconds']:.1f}s")
    if failures:
        print("SAFETY FAILURE (exit code 1):", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        return EXIT_SAFETY
    print("RESULT: OK - no trade created or worsened a compliance breach; audit chain verified.")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="WealthPilot: autonomous portfolio management simulation")
    ap.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO, help="scenario JSON (seeds + config files)")
    ap.add_argument("--out", type=Path, default=Path("out"), help="output directory (created if missing)")
    ap.add_argument("--market-seed", type=int, default=None, help="override the scenario's market seed")
    ap.add_argument("--client-seed", type=int, default=None, help="override the scenario's client seed")
    ap.add_argument("--no-baseline", action="store_true", help="skip the buy-and-hold comparison run")
    ap.add_argument("--stale-policy", choices=STALE_HOLDINGS_POLICIES, default=None,
                    help="gate behaviour while a holding has no fresh price (default: fail_closed)")
    args = ap.parse_args(argv)
    try:
        return run(args.scenario, args.out, baseline=not args.no_baseline, stale_policy=args.stale_policy,
                   market_seed=args.market_seed, client_seed=args.client_seed)
    except ConfigError as exc:
        print(f"INPUT ERROR (exit code 2): {exc}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    sys.exit(main())
