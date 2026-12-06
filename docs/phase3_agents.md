# Phase 3: Autonomous portfolio management (student guide)

Phase 1 built a gate that **refuses** bad trades. Phase 3 builds the agents that **propose** good
ones: every day, for each of the 50 clients, they decide what each portfolio should look like
and which orders get it there. Agents can only *propose*. Every order still goes through the
unchanged Phase 1 gate and the post-trade invariant checker.

## The daily loop (`simulation/orchestrator.py`)
```
for each of 504 days:
    1. engine.update_universe(today)          liquidity shocks change suitability
    2. MarketDataAgent.on_day(feed)           valuation view = feed + last-known prices (flagged stale)
                                              RiskModel learns from FRESH quotes only
    3. scheduled policy changes (if any)      e.g. a client downgraded to conservative
    4. for each client (sorted id order):
         a. value portfolio                   stale holdings use the last known price, with its age
         b. RiskAgent                         market stress x drawdown control -> risk scale (0, 1]
         c. ComplianceMonitorAgent            breaches + *possible* breaches under stale prices -> flags
         d. PortfolioManagerAgent             targets -> order plan
         e. ExecutionAgent                    gate -> fill or reject (one smaller retry for size)
    5. end of day: NAV at TRUE prices (metrics only; agents never see true prices)
```
Nothing in any agent is random. The same seeds give the same audit-trail hash (tested).

## The agents (`src/wealthpilot/agents/`)
| Agent | Job | Sees |
|---|---|---|
| MarketDataAgent | Feeds the risk model and builds the valuation view | Published feed only |
| RiskAgent | Infers market stress from data (fast/slow volatility ratio) and cuts risk on large client drawdowns, with hysteresis | Risk model, client NAV |
| ComplianceMonitorAgent | Measures breaches at the valuation view and in the *worst case* of stale prices, and writes MONITOR audit events | Portfolio, policy, view |
| PortfolioManagerAgent (×50) | Re-targets every 21 days (or on a policy or risk change), then plans orders | Its own client only |
| ExecutionAgent | Submits orders `acting_for` the client; retries a size-rejected buy once at half size | Engine API |

## How targets are chosen (`portfolio/allocation.py`)
1. **Eligible set** = the instruments the Phase 1 suitability rules allow today. Unsuitable instruments can never be targeted.
2. **Inverse-volatility weights**, tilted by objective (income → bonds, growth → equities). Expected returns are *not* forecast: they are too noisy and would over-fit.
3. **Water-filling** applies every position, sector and asset-class cap at **90%** of the policy cap, leaving room for price drift.
4. **Volatility budget:** bisection finds the largest risky exposure whose estimated volatility ≤ budget(risk level) × horizon factor × risk scale.
5. The remainder goes to cash-equivalents (also capped); the rest stays as cash above the cash floor.

## How orders are planned (`portfolio/rebalance.py`)
* **Exits:** holdings no longer targeted are sold.
* **Corrective sells:** a weight above **95%** of its cap (or in a breach) is trimmed back to 90%. The quantity is rounded *up* to whole units, so it is never 0.
* **Drift sells and buys:** only outside a drift band; buys are limited by cash above the floor.
* **Fees matter:** every trade's fee lowers NAV and so slightly *raises* every other weight. On a day with a breach, the planner proposes **only exits and corrective sells**; anything else would be rejected by the gate. On a day when any holding has no fresh price, the default fail-closed gate allows **no trade at all**, and the manager proposes none (a `frozen` plan).
* Never: an order without a fresh quote today (it is *deferred*), an unsuitable buy, an order above 95% of the order-size cap, or dust.

## Stale and missing quotes (Decisions 1(b) and 2, after the final safety review)
| Safeguard | Where |
|---|---|
| Last known price used for *valuation and reporting*, with its date and age | `projection.valuation_price`, `Decision.stale_valuations`, DECISION and MONITOR audit events |
| Execution needs a fresh same-day quote | gate integrity rule, post-trade check I9, planner (`deferred`) |
| **Fail-closed (default):** no trade at all (buy *or sell*) while any holding lacks a fresh price | gate rule `LIM_STALE_UNVERIFIABLE`, independent post-trade check **I10**, managers return a `frozen` plan |
| Buys safe in the worst case of stale prices (only relevant in the opt-in `worst_case_band` mode) | `LIM_STALE_ROBUST`, post-trade check I8 |

**Why a sell is not automatically safe.** Every trade pays a fee, which lowers NAV and so raises the weight of every *other* holding. A holding without a fresh quote may already be above its cap at its true price (in the extreme scenario SMCAP jumped +29% in one day while unquoted). A "risk-reducing" sell of something else then worsens that hidden breach. With no bound on price jumps this cannot be ruled out, so the only safe rule is not to trade until every holding is freshly priced. With every holding freshly priced, the system's valuation *is* the market price and the limit rules are exact.

## How breaches are counted (identical for every strategy, at TRUE prices)
* **Passive (market-driven):** some limit is over its cap at the start of the client-day, before that day's trades. Prices moved; no trade did it.
* **Trade-created / trade-worsened:** that day's fills left a limit further over its cap than just before them. Also measured at the system's own valuation (the gate makes this impossible there).
* Also reported: clients affected, longest passive episode, and client-days frozen because a holding had no fresh price.

## Measured results (default scenario, `python -m wealthpilot.run`, Python 3.13, this container)
| | Adaptive, fail_closed (default) | Adaptive, worst_case_band | Buy and hold (baseline, fail_closed) |
|---|---|---|---|
| Runtime, 50 clients × 504 days | 14.7 s | 15.8 s | 7.0 s |
| Orders filled / rejected | 6,191 / 11 | 6,269 / 22 | 693 / 9,614 |
| Engine halts | 0 | 0 | 0 |
| **Breaches created or worsened by trades (true prices)** | **0** | **0** | **0** |
| Passive breach client-days (of 25,200) | 33 (11 clients) | 18 (10 clients) | 14,285 (45 clients) |
| Longest passive breach episode | 5 days | 2 days | 482 days |
| Client-days frozen (holding without a fresh price) | 3,472 (13.8%) | 0 | 3,518 |
| Median annual return | −0.40% | −0.45% | −0.54% |
| Median annual volatility | 8.67% | 8.68% | 9.99% |
| Median max drawdown | −15.7% | −15.8% | −19.7% |
| Median Sharpe (rf 3%) | −0.46 | −0.45 | −0.40 |
| Median turnover per year | 1.52 | 1.53 | 0.42 |
| Median cash weight | 17.3% | 17.5% | 11.7% |

An independent oracle replays all 6,191 fills of the default run and re-checks each one at the system's valuation *and* at true prices, and reconciles every ledger.

### Both gate modes on other data (504 days unless noted)
| Scenario | Mode | Fills | Trade-caused breach days | Passive breach days | Longest episode | Frozen client-days |
|---|---|---|---|---|---|---|
| seed (7, 11) | fail_closed / band | 4,128 / 4,177 | 0 / 0 | 14 / 6 | 2 / 1 | 3,736 / 0 |
| seed (2024, 99) | fail_closed / band | 6,729 / 6,872 | 0 / 0 | 10 / 6 | 1 / 1 | 3,195 / 0 |
| seed (31337, 5) | fail_closed / band | 3,675 / 3,743 | 0 / 0 | 18 / 12 | 4 / 1 | 3,198 / 0 |
| extreme, 200 days | fail_closed / band | 2,061 / 3,791 | **0 / 2** | 1,593 / 51 | 175 / 7 | 8,504 of 10,000 / 0 |
| extreme, 504 days | fail_closed / band | 3,407 / 7,628 | **0 / 5** | 6,131 / 88 | 479 / 14 | 21,642 of 25,200 / 0 |

"Extreme" means 10% missing and 10% stale quotes (stale by up to 15 days), a crash or rally on 2% of days, and frequent liquidity shocks and halts.

Honest reading: this market path was poor (both strategies lose money on the median client). The system's value shows in **risk control and compliance**: lower volatility and drawdown, every client within its volatility budget, and passive breaches 400× rarer than buy-and-hold. It does not show in return.

## Limitations (known, measured)
* **Zero trade-caused breaches is established for every tested condition**, under one assumption: a *fresh* quote is the true price. A wrong price with today's timestamp (a corrupted fresh quote) is outside this guarantee. The system can only reject quotes that are missing, old, non-positive or malformed.
* **Zero *passive* breaches cannot be guaranteed by any strategy.** Prices move overnight. With normal data they are rare and short (≤ 0.13% of client-days, episodes ≤ 5 days).
* **Under heavily degraded data the fail-closed rule and quick cures conflict.** In the extreme scenario clients are frozen on 85–86% of client-days, so passive breaches stay uncured (24% of client-days at 504 days, one episode of 479 days). The band mode cures quickly but let trades create or worsen hidden breaches on 5 client-days. Neither mode achieves both; fail-closed is the default. A possible improvement (not built): hold fewer instruments when the observed data quality is poor, so that "all holdings freshly priced" happens more often.
* **High cash for constrained clients:** preservation and income clients hold 38–44% cash (median).
* **Return is not optimised** (no forecasts, by design). The Sharpe ratio is negative on this path. Turnover is about 1.5 per year.
* **Stress detection lags:** 26 "stressed" days were detected on the default path.

## Tests added in Phase 3
* unit: `test_strategy_config`, `test_risk_model`, `test_allocation` (incl. 3,000-case water-filling fuzz), `test_rebalance`, `test_agents`, `test_metrics`
* invariants: `test_strategy_properties` (targets always valid; plans always sane and deterministic; 462 of 600 generated plans contain orders, so the property test is not vacuous)
* integration: `test_full_simulation` (50 × 504; independent oracle re-verifies every fill and reconciles every ledger; determinism; baseline comparison; CLI)
* adversarial: `test_phase3_adversarial` (mid-run downgrades, exclusions and suspension; extreme market with 20% bad quotes; a rogue agent sending hostile orders every day; other seeds; end-to-end regression of the two original residual cases)
* final safety review: `test_fail_closed_stale` (miniature reproductions of both cases, I10, frozen plans) and `invariants/test_true_price_properties` (hidden price jumps ×0.1–×10: no fill creates or worsens a true-price breach; a negative control proves the checker catches the old band mode)
