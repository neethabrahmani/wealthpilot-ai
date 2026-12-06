# wealthpilot-ai
Autonomous Multi-Client Portfolio Management & Compliance Intelligence System
(Yubi Engineering Campus Challenge, **Problem 5 – Autonomous Portfolio Management System**)

> **Status: Phases 1–2 of 4 complete.** The compliance and suitability engine, the seeded 504-day
> market simulator and the 50-client generator are built and tested. The agents and orchestrator,
> the one-command run and the Dockerfile come in later phases.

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
  config.py     Scenario = seeds + config files
  datagen.py    CLI to inspect any seed's market and clients
config/         market.default.json, clients.default.json, scenario.default.json
tests/
  unit/         per-component tests
  invariants/   Hypothesis property tests (P1–P8)
  adversarial/  50-client hostile order flow, crashes, replay and spam attacks
  integration/  50 generated clients x 504 days through the Phase 1 engine
docs/
  requirements.md            official requirements → feature mapping
  phase1_compliance_engine.md module guide (Phase 1)
  phase2_market_and_clients.md module guide (Phase 2)
  ai_audit_log.md            AI mistakes found and fixed (for SUBMISSION.md section 8)
```

## Run the tests
```bash
python3 -m venv .venv && . .venv/bin/activate
make install   # pinned dependencies from requirements.lock
make test      # full suite
```

## Inspect generated data
```bash
PYTHONPATH=src python -m wealthpilot.datagen --market-seed 2 --client-seed 2 --clients
```
