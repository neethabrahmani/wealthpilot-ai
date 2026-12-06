# wealthpilot-ai
Autonomous Multi-Client Portfolio Management & Compliance Intelligence System
(Yubi Engineering Campus Challenge, **Problem 5 – Autonomous Portfolio Management System**)

> **Status: Phase 1 of 4 complete.** The compliance and suitability engine is built and tested.
> The market simulator, the agents, the one-command run and the Dockerfile come in later phases.

## Core guarantee
No unsuitable or non-compliant trade can execute. The system is **fail-closed**: any doubt, error or malformed input means the trade is rejected, and every decision is written to a tamper-evident audit trail.

## Layout
```
src/wealthpilot/
  domain/       immutable Decimal-based models (ClientPolicy, Instrument, Portfolio, Order, MarketSnapshot)
  compliance/   pre-trade gate (integrity → suitability → limits), post-trade invariant checker
  execution/    ExecutionEngine: the only component that changes a portfolio
  audit/        append-only SHA-256 hash-chained audit trail
tests/
  unit/         per-component tests
  invariants/   Hypothesis property tests (P1–P8)
  adversarial/  50-client hostile order flow, crashes, replay and spam attacks
docs/
  requirements.md            official requirements → feature mapping
  phase1_compliance_engine.md module guide
  ai_audit_log.md            AI mistakes found and fixed (for SUBMISSION.md section 8)
```

## Run the tests
```bash
python3 -m venv .venv && . .venv/bin/activate
make install   # pinned dependencies from requirements.lock
make test      # full suite
```
