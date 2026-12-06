"""Inspect generated data: `python -m wealthpilot.datagen [--market-seed N] [--client-seed N]`."""

from __future__ import annotations

import argparse
import json
import time

from wealthpilot.clients import population_summary
from wealthpilot.config import DEFAULT_SCENARIO, Scenario


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scenario", default=str(DEFAULT_SCENARIO))
    ap.add_argument("--market-seed", type=int)
    ap.add_argument("--client-seed", type=int)
    ap.add_argument("--clients", action="store_true", help="also print every client profile")
    args = ap.parse_args(argv)

    scenario = Scenario.load(args.scenario).with_seeds(args.market_seed, args.client_seed)
    t0 = time.perf_counter()
    path, accounts = scenario.build()
    elapsed = time.perf_counter() - t0
    market = path.summary()
    returns = market.pop("total_return")
    print(json.dumps({"market": market, "clients": population_summary(accounts),
                      "build_seconds": round(elapsed, 3)}, indent=2))
    print("2y total return by instrument:", json.dumps(returns))
    if args.clients:
        for a in accounts:
            p = a.policy
            print(f"{a.client_id} {a.archetype:12s} risk={int(p.risk_tolerance)} {p.objective.value:20s} "
                  f"h={p.horizon_years:2d}y liq<={p.max_liquidity_days:3d}d pos<={p.max_position_weight} "
                  f"cash>={p.min_cash_weight} excl={sorted(p.excluded_sectors | p.excluded_symbols)} "
                  f"suitable={len(a.suitable_symbols)} cash={a.initial_portfolio.cash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
