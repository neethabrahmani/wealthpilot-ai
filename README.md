# wealthpilot-ai
Autonomous Multi-Client Portfolio Management & Compliance Intelligence System
(Yubi Engineering Campus Challenge, **Problem 5 – Autonomous Portfolio Management System**)

> **Status: Phases 1–3 of 4 complete.** Compliance and suitability engine, seeded 504-day market
> simulator, 50-client generator, and autonomous agents (allocation, risk, rebalancing, orchestration)
> are built and tested. The Dockerfile, `make run` and SUBMISSION.md come in Phase 4.

## Core guarantee
No unsuitable or non-compliant trade can execute. The system is **fail-closed**: any doubt, error or malformed input means the trade is rejected, and every decision is written to a tamper-evident audit trail.

## Layout
```
src/wealthpilot/
  domain/       immutable Decimal-based models (ClientPolicy, Instrument, Portfolio, Order, MarketSnapshot)
  compliance/   pre-trade gate (integrity → suitability → limits), post-trade invariant checker
  execution/    ExecutionEngine: the only component that changes a portfolio
  audit/        append-only SHA-256 hash-chained audit trail
  market/       seeded market: regimes, GARCH volatility, fat tails, crashes and rallies, liquidity shocks, bad quotes
  clients/      seeded generator of distinct, feasible client accounts from archetype ranges
  strategy/     validated strategy config (risk budgets, tilts, buffers, bands)
  portfolio/    risk model (EWMA + priors), allocation optimiser (water-filling + vol budget), rebalancer
  agents/       MarketData, Risk, ComplianceMonitor, PortfolioManager (x50), Execution
  simulation/   orchestrator (daily multi-agent loop) and metrics at true prices
  run.py        CLI: full simulation + buy-and-hold baseline -> out/report.json, out/audit_*.jsonl
  config.py     Scenario = seeds + config files
  datagen.py    CLI to inspect any seed's market and clients
config/         market, clients, strategy and scenario JSON (all behaviour is configuration)
tests/
  unit/         per-component tests
  invariants/   Hypothesis property tests (P1–P8)
  adversarial/  50-client hostile order flow, crashes, replay and spam attacks
  integration/  50 x 504 days: Phase 1 engine compatibility + full autonomous simulation with an independent oracle
docs/
  requirements.md            official requirements → feature mapping
  phase1_compliance_engine.md module guide (Phase 1)
  phase2_market_and_clients.md module guide (Phase 2)
  phase3_agents.md           module guide + measured results (Phase 3)
  ai_audit_log.md            AI mistakes found and fixed (for SUBMISSION.md section 8)
```

## Run the tests
```bash
python3 -m venv .venv && . .venv/bin/activate
make install   # pinned dependencies from requirements.lock
make test      # full suite
```

## Run the simulation
```bash
PYTHONPATH=src python -m wealthpilot.run            # adaptive system + buy-and-hold baseline (about 25 s)
PYTHONPATH=src python -m wealthpilot.run --no-baseline --scenario config/scenario.default.json --out out
```

## Inspect generated data
```bash
PYTHONPATH=src python -m wealthpilot.datagen --market-seed 2 --client-seed 2 --clients
```
