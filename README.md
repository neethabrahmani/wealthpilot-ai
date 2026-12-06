# WealthPilot AI

**Autonomous multi-client portfolio management with fail-closed compliance.**
Yubi Engineering Campus Challenge, **Problem 5: Autonomous Portfolio Management System**.

**Live dashboard:** https://wealthpilot-ai-neetha.streamlit.app

```bash
make run          # the one command: 50 clients x 504 trading days, about 24 s, needs only Python 3.12/3.13
```

---

## Live Interactive Dashboard
**https://wealthpilot-ai-neetha.streamlit.app**

The dashboard is an **optional presentation layer** over the **same WealthPilot engine**. Every order
still goes through the existing agents, the pre-trade compliance gate, the execution engine, the
post-trade invariant checker and the hash-chained audit trail. The dashboard adds no investment or
compliance logic of its own, and it **does not replace the CLI**: `make run` and Docker (below) remain
the reproducible, one-command way to run the full challenge scenario.

- **Synthetic sample data:** *Load Sample Data* generates the default scenario with the existing
  generators: 50 clients × 504 trading days, with the seeds shown so the run can be reproduced.
- **CSV / JSON uploads:** upload client profiles, existing portfolios (holdings and cash) and market
  data. The files are validated, and you see a preview with every error and warning; nothing runs until
  you confirm.
- **Client profiles with the synthetic market:** upload only clients and holdings, and use the
  simulated market for prices.
- **Portfolio Analytics:** portfolio value and drawdown over time, client comparison, allocation by
  asset class, sector or symbol, cash allocation, and return and risk metrics per client.
- **Compliance Monitoring:** approved and rejected orders with the failed rule codes, and breaches
  *created* or *worsened* by trades. **Passive (market-driven) breaches** are shown separately: prices
  can push a portfolio over a limit without any trade, so they are not always zero.
- **Audit Trail verification:** the chain is re-verified after every run, with filters, event details
  and a JSONL download.

Results depend on the data and seeds, and investment returns are not guaranteed: in the default
synthetic scenario the median client's annual return is slightly negative (see §10).
Setup, input schemas, templates and known limitations: **[docs/dashboard.md](docs/dashboard.md)**.

---

## 1. Problem statement
> *Engineer multi-agent systems to execute continuous asset management across 50 distinct client
> accounts over a simulated two-year horizon with zero compliance breaches or unsuitable trades.*

Every client has their own objective, risk tolerance, horizon, liquidity need, exclusions and
portfolio limits. Every executed trade must be **suitable** for that client and **compliant**
with their limits. This must hold through crashes, rallies, liquidity shocks, regime changes and
missing or stale market data.

## 2. Project overview
WealthPilot simulates a seeded two-year market (504 trading days, 22 instruments in 6 asset classes)
and 50 generated client accounts. A set of deterministic agents manages every account every day.
Agents can only **propose** orders. The only way to change a portfolio is through the
`ExecutionEngine`, which has two independent layers:

1. a **pre-trade gate** (integrity → suitability → limits) that issues a signed approval token only if every rule passes;
2. a **post-trade invariant checker** that re-verifies the result independently and **halts the engine** on any violation.

Every decision is written to a SHA-256 **hash-chained audit trail**. No LLM or external service is
used at runtime: every decision is reproducible from the seeds.

## 3. Key features
- **Fail-closed compliance:** any error, malformed order, missing price or doubt means rejection. The approval token is bound to the exact order and portfolio state (HMAC), so it cannot be replayed or forged.
- **Suitability:** product risk ≤ client tolerance (capped by objective), horizon, liquidity (stressed during liquidity shocks), complex products, sector and symbol exclusions, permitted asset classes.
- **Limits** checked on the *post-trade* portfolio: position, sector and asset-class caps, minimum cash, order size, no shorts or leverage. Uses a **non-worsening** rule, so a trade may never create or worsen a breach. Passive (market-driven) breaches may only be reduced.
- **Stale and missing data:** valuation may use the last known price (flagged with its age and audited). Execution always needs a fresh same-day quote. **No trade at all** happens for a client while any of its holdings lacks a fresh price, because a hidden price jump could make even a sell worsen a breach (see §11).
- **Autonomous agents:**
  - a risk-budgeted allocation (inverse-volatility, objective tilts, water-filling under caps buffered at 90%, volatility-budget bisection);
  - an EWMA risk model with data-driven stress detection and drawdown control;
  - a rebalancer with preventive near-limit trims.
- **Honest measurement:** performance and breach metrics are computed at *true* prices the agents never see. Passive breaches are reported separately from trade-caused ones. The run fails (exit 1) if any trade caused a breach.
- **Reproducible:** identical seeds give byte-identical audit files (verified across CPython 3.12.16 in Docker and 3.13.18 locally). Dependencies are pinned with SHA-256 hashes, and the Docker base image is pinned by digest.

## 4. Architecture and agent responsibilities
```
                      seeded MarketSimulator (true prices, published feed with gaps/stale quotes)
                                            │ feed only
 ┌──────────────────────────────── Orchestrator: daily loop, clients in sorted order ───────────────────────────────┐
 │ MarketDataAgent ── valuation view (fresh quotes + last-known prices, flagged stale) ──► RiskModel (fresh only)   │
 │ for each client:                                                                                                 │
 │   RiskAgent ............ market stress (fast/slow vol) x drawdown control → risk scale                           │
 │   ComplianceMonitor .... breaches + possible breaches under stale prices → flags, MONITOR audit events           │
 │   PortfolioManager ..... targets (suitable set, caps x 0.9, vol budget) → plan: exits, corrective trims, drift,  │
 │                          cash-limited buys; frozen plan if any holding lacks a fresh price                       │
 │   ExecutionAgent ....... submits acting_for this client only; one smaller retry for size rejections              │
 │                                   │                                                                              │
 │                                   ▼                                                                              │
 │   ExecutionEngine: PreTradeGate (integrity → suitability → limits) → HMAC token → PostTradeInvariantChecker      │
 │                    (I1–I10, halts on violation) → commit → hash-chained AuditTrail                               │
 │ end of day: NAV and breach accounting at TRUE prices (metrics only)                                              │
 └──────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```
| Agent | Responsibility | Can it change a portfolio? |
|---|---|---|
| MarketDataAgent | Turns the published feed into a valuation view; feeds the risk model with fresh quotes only | No |
| RiskAgent | Infers market stress from data; cuts a client's risk after a large drawdown (with hysteresis) | No |
| ComplianceMonitorAgent | Measures actual and *possible* (stale-price worst case) breaches; audits them | No |
| PortfolioManagerAgent (×50) | Decides targets and proposes orders for its own client | No: proposes only |
| ExecutionAgent | Submits orders on behalf of exactly one client | No: the engine decides |
| ExecutionEngine + PreTradeGate + PostTradeInvariantChecker | The only path to a fill | Yes, only if both layers pass |

Module guides with the reasoning behind each design: [`docs/phase1_compliance_engine.md`](docs/phase1_compliance_engine.md),
[`docs/phase2_market_and_clients.md`](docs/phase2_market_and_clients.md), [`docs/phase3_agents.md`](docs/phase3_agents.md).

## 5. Technology stack
| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 / 3.13 (standard library only at runtime) | No runtime dependencies to break, so the run works offline |
| Money | `decimal.Decimal`, whole units | Ledgers reconcile to the cent; floats are refused |
| Data model | frozen dataclasses | Portfolios cannot be mutated, only replaced after both checks |
| Integrity | HMAC-SHA256 approval tokens, SHA-256 hash-chained audit | Tamper-evident, replay-proof |
| Tests | pytest 9.1.1, Hypothesis 6.170.29 (derandomised) | Unit, property, integration, adversarial and end-to-end |
| Container | Docker, `python:3.12-slim` pinned by digest | Reproducible build |

## 6. Repository structure
```
src/wealthpilot/
  domain/       immutable Decimal models: ClientPolicy, Instrument, Portfolio, Order, MarketSnapshot
  compliance/   suitability and limit rules, pre-trade gate, post-trade invariant checker, projections
  execution/    ExecutionEngine: the only component that changes a portfolio; last-known-price book
  audit/        append-only SHA-256 hash-chained audit trail (JSONL export, verified load)
  market/       seeded market: regimes, GARCH volatility, fat tails, crashes and rallies, liquidity shocks, bad quotes
  clients/      seeded generator of distinct, feasible clients from archetype ranges
  strategy/     validated strategy configuration
  portfolio/    risk model, allocation optimiser, rebalancing planner
  agents/       MarketData, Risk, ComplianceMonitor, PortfolioManager, Execution
  simulation/   orchestrator and metrics
  datasets/     validated CSV/JSON uploads -> the engine's own input types (dashboard)
  service.py    runs the engine + CLI-identical safety checks;  views.py: read-only result tables
  run.py        CLI behind `make run` / Docker;  datagen.py: inspect generated data
dashboard/      Streamlit app (optional; presentation only)
examples/       example upload dataset + blank templates (generated: make examples)
config/         scenario (seeds), market, clients, strategy JSON
tests/          unit/ invariants/ integration/ adversarial/ e2e/ datasets/ dashboard/  (+ shared factories, oracle)
docs/           requirements mapping, module guides, AI assistance audit log
Dockerfile  Makefile  pyproject.toml  requirements.lock / requirements-dashboard.lock (hash-pinned)  SUBMISSION.md
```

## 7. Installation and execution
**One command (needs only Python 3.12 or 3.13; no install step):**
```bash
make run
```
It runs the system and a buy-and-hold baseline over 50 clients × 504 days. It writes
`out/report.json` and `out/audit_adaptive.jsonl` / `out/audit_buy_and_hold.jsonl`, re-verifies both
audit chains from disk, and prints a summary.

**With Docker:**
```bash
docker build -t wealthpilot .
docker run --rm wealthpilot
```
To keep the output files on the host, owned by you:
```bash
mkdir -p out && docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/out:/app/out" wealthpilot
```
`make docker-run` does both steps.

**Other options**
```bash
make run SEEDS="--market-seed 7 --client-seed 11"   # any seeds (out-of-sample runs)
PYTHONPATH=src python3 -m wealthpilot.run --help      # --scenario, --out, --no-baseline, --stale-policy
make verify                                           # re-verify the audit files in out/
```

**Exit codes:**
- `0`: OK.
- `1`: **safety failure**: the engine halted, the audit chain failed verification, or a trade created or worsened a breach. The reason is printed to stderr.
- `2`: invalid input (missing or invalid configuration, unwritable output folder), with a clear message.

### Interactive dashboard (optional)
A Streamlit dashboard runs the **same engine**. You can load the synthetic sample, upload your own
clients, holdings and market data (CSV or JSON, validated and previewed before anything runs), or use
your own clients with the synthetic market. It shows portfolio analytics, compliance (with passive
breaches kept separate from trade-caused ones) and the verified audit trail.
```bash
make dashboard-install     # hash-pinned: requirements-dashboard.lock
make dashboard             # http://localhost:8501
```
Schemas, templates, the example dataset and known limitations: [`docs/dashboard.md`](docs/dashboard.md).
The CLI and Docker image above do not need it.

## 8. Configuration and seeds
A **scenario** file (`config/scenario.default.json`) names the seeds and three configuration files:

| File | Controls |
|---|---|
| `market.default.json` | instruments, regimes and transition matrix, GARCH, crash/rally/liquidity-shock probabilities, missing/stale quote rates |
| `clients.default.json` | number of clients, archetype weights and parameter ranges (risk, objective, horizon, caps, exclusions) |
| `strategy.default.json` | volatility budgets by risk level, objective tilts, buffers and bands, risk-model and drawdown settings |

Nothing is hard-coded per client: every client and every decision derives from these files and the two
seeds (`market_seed` 20261206, `client_seed` 50 by default). All files are validated on load. Invalid
values exit with code 2.

## 9. Testing
```bash
make install       # pip install --require-hashes -r requirements.lock  (pytest, hypothesis)
make test          # the full suite, about 4-5 min (287 tests)
make test-fast     # everything except the end-to-end runs
make test-docker   # also builds and runs the Docker image (needs network access to PyPI)
make test-dashboard  # upload validation + dashboard tests (needs: make dashboard-install)
```

| Suite | What it proves |
|---|---|
| `tests/unit` | every rule, the gate, the engine, the audit trail, the market, clients, risk model, allocation, rebalancer, agents, metrics, the fail-closed stale-price rule |
| `tests/invariants` | Hypothesis properties: no bad trade ever fills; rejections never change state; determinism; targets always valid; **no fill creates or worsens a breach at true prices under hidden price jumps ×0.1–×10** (with a negative control) |
| `tests/integration` | 50 × 504 runs; an independent oracle replays and re-checks **every fill** (suitability, fresh price, limits at the system's valuation *and* at true prices) and reconciles every ledger |
| `tests/adversarial` | hostile order streams, a compromised gate, a rogue agent, mid-run policy downgrades, extreme market and data |
| `tests/datasets` | uploads: every validation rule, CSV = JSON, conversion to engine inputs, an independent re-check of every fill made from uploaded data, restrictions and fail-closed with uploads, tamper detection, determinism |
| `tests/dashboard` | the Streamlit app headless (AppTest): every page, upload → preview → confirm → run, sample run identical to `make run` (skipped without Streamlit) |
| `tests/e2e` | the real CLI as a subprocess within the 3-minute budget; byte-identical reruns; other seeds; malformed inputs give exit 2; a deliberately broken engine gives exit 1; Docker (opt-in) |

## 10. Sample output (`make run`, default seeds, Python 3.13.18; real output)
```
WealthPilot: scenario=scenario.default.json market_seed=20261206 client_seed=50 clients=50 days=504 python=3.13.18
[adaptive] 50 clients x 504 days in 16.0s
  orders: filled=6191 rejected=11 retries=6 engine_halted=False
  audit chain: verified (15938 events, head 83b80838a1e124dd...)
  breaches at TRUE prices over 25200 client-days (stale_holdings_policy=fail_closed):
    passive, market-driven (over a cap at start of day): 33 (11 clients, longest episode 5 days)
    created by trades: 0   worsened by trades: 0   (at the system's own valuation: 0)
  client-days frozen because a holding had no fresh price: 3472
  median per client: ann_return=-0.0040, ann_vol=0.0867, sharpe=-0.4604, max_drawdown=-0.1567, turnover=1.5217, avg_cash_weight=0.1728, vol_to_budget=0.6749
  top rejection reasons: {'LIM_ASSET_CLASS': 6, 'LIM_POSITION': 3, 'LIM_SECTOR': 2}
[buy_and_hold] 50 clients x 504 days in 7.2s
  orders: filled=693 rejected=9614 retries=4807 engine_halted=False
  audit chain: verified (11056 events, head 6df91183635a6901...)
  breaches at TRUE prices over 25200 client-days (stale_holdings_policy=fail_closed):
    passive, market-driven (over a cap at start of day): 14285 (45 clients, longest episode 482 days)
    created by trades: 0   worsened by trades: 0   (at the system's own valuation: 0)
  client-days frozen because a holding had no fresh price: 3518
  median per client: ann_return=-0.0054, ann_vol=0.0999, sharpe=-0.3984, max_drawdown=-0.1970, turnover=0.4244, avg_cash_weight=0.1173, vol_to_budget=0.7812
  top rejection reasons: {'LIM_POSITION': 9280, 'LIM_ASSET_CLASS': 3074, 'LIM_SECTOR': 950}
report: out/report.json   total wall-clock: 23.8s
RESULT: OK - no trade created or worsened a compliance breach; audit chain verified.
```
`report.json` contains, per strategy: all counts, breach metrics, the audit head hash, median, mean,
min and max of every metric, per-archetype medians, and per-client results.

## 11. Limitations and known trade-offs
- **Zero trade-caused breaches holds under one data assumption:** a *fresh* quote is the true price. A wrong price stamped with today's date cannot be detected. Missing, old, non-positive or malformed quotes are rejected.
- **Passive breaches cannot be prevented by any strategy** (prices move overnight). With normal data they are rare and short: 33 of 25,200 client-days, longest episode 5 days.
- **Fail-closed versus cure speed under badly degraded data:**
  - In an extreme scenario (10% missing and 10% stale quotes daily, frequent crashes and halts), clients are frozen on 85–86% of client-days, so passive breaches stay uncured: 24% of client-days over 504 days, one episode of 479 days.
  - The alternative `--stale-policy worst_case_band` cures quickly, but let trades create or worsen hidden breaches on 5 client-days.
  - Neither achieves both. Fail-closed is the default.
- **Return is not optimised:** there are no return forecasts, by design (robustness over over-fitting). On the default path the median client loses 0.4% a year (buy-and-hold: −0.54%). The benefit is lower volatility, lower drawdown and far fewer breaches.
- **Cash drag:** constrained clients (preservation, income) hold 38–44% cash, because few instruments are suitable and the caps are tight.
- **Scale:** single process. 500 clients × 504 days took 153.8 s for the system alone (linear in clients), so a 10× `make run` with the baseline would exceed 3 minutes. See SUBMISSION.md §7.
