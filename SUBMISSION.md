# Problem 5: Autonomous Portfolio Management System

- **Candidate name:** `KANDERI NEETHA BRAHMANI`
- **Institution and roll number:** `VELLORE INSTITUTE OF TECHNOLOGY`, `23BCE2127`
- **GitHub link:** `https://github.com/neethabrahmani/wealthpilot-ai`
- **Target commit hash:** `570e785`

## 1. Problem Definition
Manage 50 distinct clients autonomously for 504 trading days with zero compliance breaches or unsuitable trades. Prices alone can push a portfolio over a limit. So the target is: **no executed trade creates or worsens a breach**, and passive (market-driven) breaches are reported and cured.

## 2. Solution Approach with use case
1. Client policies (risk, objective, horizon, liquidity, exclusions, caps) come from seeded archetypes.
2. Daily, the client's PortfolioManager targets *suitable* instruments only. It proposes trims near or over caps, exits unsuitable holdings, then buys within its cash.
3. The engine's pre-trade gate checks integrity, suitability and post-trade limits, then signs a token. An independent checker re-verifies each fill, halting on violation. Everything is hash-chain audited.
4. Rejections change nothing; reasons are logged.

**Trade-offs:** fail-closed rejection on doubt; no return forecasts (over-fitting risk); deterministic rules, not an LLM.

## 3. UI Design
No graphical UI was built. The interface is a CLI (`make run` or `docker run`):
- It prints fills, rejection reasons, passive versus trade-caused breaches, audit status and metrics.
- It writes `report.json` (per-client results) and audit JSONL.
- Exit codes: 0 safe, 1 safety failure, 2 invalid input.

## 4. Architecture & Technical Approach
- **Layers:** seeded market (regimes, GARCH, shocks, missing/stale quotes) → five agents → ExecutionEngine (sole writer).
- **Limits** are linear inequalities on post-trade weights, w_i = q_i·p_i/NAV ≤ cap_i, plus a cash floor, no shorts and order-size limits. **Non-worsening:** a breached constraint's excess may not grow.
- **Allocation:** EWMA inverse-volatility weights with objective tilts; water-filling under caps×0.9; cash bisection to a volatility budget; de-risking under stress or drawdown.
- **Structures:** `Decimal` money; frozen dataclasses; state-bound HMAC tokens; SHA-256 audit chain. Standard library only at runtime; dependencies pinned by hash and digest.

## 5. Invariants, Concurrency & Edge Conditions
**Re-checked after every fill (I1–I10):**
- suitability and limits; no shorts or leverage; cash ≥ floor;
- ledger reconciliation; a valid token;
- no breach created or worsened;
- no fill while any holding lacks a fresh price.

**287 tests:**
- Hypothesis properties: fills at *true* prices under hidden jumps of ×0.1–×10, with a negative control that does detect violations in the unsafe mode.
- An independent oracle re-checks every fill of full runs.
- Adversarial: hostile orders, a compromised gate, a rogue agent, policy downgrades, extreme data.
- End-to-end: byte-identical reruns; exit 1 when the gate and checker are deliberately broken.

**Concurrency:** one engine, clients sequential; state-bound tokens reject stale approvals.

## 6. Empirical Benchmarks & Performance Metrics
Python 3.13.18, Linux x86_64, single thread, seeds 20261206/50.

| Default run | Adaptive | Buy-and-hold |
|---|---|---|
| Fills / rejections | 6,191 / 11 | 693 / 9,614 |
| Trade-created / worsened breach days | **0 / 0** | 0 / 0 |
| Passive breach client-days (longest) | 33 (5 days) | 14,285 (482) |
| Median annual return / volatility / Sharpe | −0.40% / 8.67% / −0.46 | −0.54% / 9.99% / −0.40 |
| Median max drawdown | −15.7% | −19.7% |

- **Other seeds** (7/11, 2024/99, 31337/5): 0 trade-caused breaches; passive breach client-days 14, 10 and 18.
- **Runtime and throughput:** `make run` 23.4 s, Docker 27.0 s; 1,631 client-days/s.
- **Order latency:** p50 576 µs, p99 1.1 ms.
- **Assumption:** fresh quotes are true prices.

## 7. Trade-Off Analysis & Scalability Limits
- **Fail-closed versus cure speed:**
  - With 10% missing and 10% stale quotes daily, clients are frozen on 86% of client-days. Passive breaches persist (6,131 client-days; one episode of 479 days).
  - The opt-in band mode cures within 14 days but had 5 trade-caused breach days.
  - Neither guarantees both; we chose safety.
- **Return versus safety:** constrained archetypes hold 38–44% cash.
- **10× scale (measured):**
  - 500 clients ran in 153.8 s (linear), 238 MB, 0 trade-caused breaches.
  - Bottlenecks: breach measurement (~40%), targets (25%), engine checks (21%). With the baseline, a 10× run exceeds 3 minutes.
  - Remedy (not built): shard clients across processes, each with its own engine and audit chain.

## 8. AI Assistance Audit Log
**Tool:** Claude Code (Anthropic), for code, tests and docs; the candidate reviewed each phase. Full log: `docs/ai_audit_log.md`.
- **"Sells are always safe":** the gate allowed sells under stale valuations. A sell's fee raises an unquoted holding's weight, and its true price may have jumped, so two trades worsened hidden breaches. **Fix:** fail-closed rule plus invariant I10; regression tests replay both cases.
- **Corrective sells rounded to zero** (35-day breach); now rounded up.
- **Vacuous property test:** negative control found nothing; generators strengthened.
- Also: token not bound to price; GARCH volatility explosion.
