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
* **Corrective sells:** a weight above **95%** of its cap (or in a breach, or possibly in a breach under stale prices) is trimmed back to 90%.
* **Drift sells and buys:** only outside a drift band; buys are limited by cash above the floor.
* **Fees matter:** every trade's fee lowers NAV and so slightly *raises* every other weight. On a day with a breach or a stale valuation, the planner proposes **only exits and corrective sells**; anything else would be rejected by the gate or could worsen a hidden breach.
* Never: an order without a fresh quote today (it is *deferred*), an unsuitable buy, an order above 95% of the order-size cap, or dust.

## Stale and missing quotes (Decisions 1(b) and 2)
| Safeguard | Where |
|---|---|
| Last known price used for *valuation*, with its date and age | `projection.valuation_price`, `Decision.stale_valuations`, DECISION and MONITOR audit events |
| Execution needs a fresh same-day quote | gate integrity rule, post-trade check I9, planner (`deferred`) |
| No risk-increasing trade if stale prices make checks unreliable | `LIM_STALE_ROBUST`: buys must be safe in the worst case of price × (1 ± 0.05·√age); none at all once a holding is > 10 days stale |
| Stale prices never hide a breach the system *can* see | the monitor's worst-case flags trigger corrective sells; post-trade check I8 |
| Measured residual | `client_days_trades_worsened_true_price_breach` (0 in all normal-data runs; see the AI audit log, entry 16) |

## Measured results (default scenario, `python -m wealthpilot.run`, Python 3.13, this container)
| | Adaptive (the system) | Buy and hold (baseline, same gate) |
|---|---|---|
| Runtime, 50 clients × 504 days | 14.7 s | 9.1 s |
| Orders filled / rejected | 6,301 / 29 | 693 / 11,356 |
| Engine halts, invariant violations | 0, 0 | 0, 0 |
| Client-days starting in a market-driven breach* | **45 of 25,200 (0.18%)** | 14,279 (56.7%) |
| Median annual return | −0.49% | −0.54% |
| Median annual volatility | 8.69% | 9.78% |
| Median max drawdown | −15.8% | −19.3% |
| Median Sharpe (rf 3%) | −0.45 | −0.40 |
| Median turnover per year | 1.52 | 0.42 |
| Median cash weight | 17.4% | 11.7% |
| Median realised vol / budget | 0.67 | 0.78 (max 1.30) |

\* A *passive* breach: prices moved overnight and a weight crossed its cap. No trade created or worsened one; an independent oracle replays and re-checks all 6,301 fills. Adaptive is counted by the monitor at the start of the day; the baseline is counted at the end of the day.

Honest reading: this market path was poor (both strategies lose money before fees on the median client). The system's value shows in **risk** (lower volatility and drawdown, every client within its volatility budget, limits kept 300× better), not in return. Other seeds: (7, 11) −3.5%, (2024, 99) +4.7%, (31337, 5) +3.3% median annual return, each with 0 halts and 8–26 rejections.

## Limitations (known, measured)
* **High cash for constrained clients:** preservation and income clients hold 38–44% cash (median). Their few suitable instruments × position caps × 90% buffer cannot absorb more, so cash is the only compliant place.
* **Return is not optimised:** there are no return forecasts, by design (robustness over over-fitting). The Sharpe ratio is negative on this path.
* **Turnover of about 1.5 per year** comes from monthly re-targeting and near-limit trims. Fees are modelled at 5 bps.
* **Hidden breaches:** a price jump larger than the worst-case band, on an instrument without a quote, cannot be seen. It is measured (entry 16) and is fee-sized only.
* **Stress detection lags:** 26 "stressed" days were detected; the fast/slow ratio needs some days to react.

## Tests added in Phase 3
* unit: `test_strategy_config`, `test_risk_model`, `test_allocation` (incl. 3,000-case water-filling fuzz), `test_rebalance`, `test_agents`, `test_metrics`
* invariants: `test_strategy_properties` (targets always valid; plans always sane and deterministic; 462 of 600 generated plans contain orders, so the property test is not vacuous)
* integration: `test_full_simulation` (50 × 504; independent oracle re-verifies every fill and reconciles every ledger; determinism; baseline comparison; CLI)
* adversarial: `test_phase3_adversarial` (mid-run downgrades, exclusions and suspension; extreme market with 20% bad quotes; a rogue agent sending hostile orders every day; other seeds)
