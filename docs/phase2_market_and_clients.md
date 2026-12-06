# Phase 2: Market Simulator and Client Generator, explained

> Goal: produce **realistic, reproducible, never-hardcoded** test worlds: a two-year market and 50 different clients. The same seed always gives the same world; a new seed gives a new one.

## How the pieces fit
```
config/scenario.default.json ── market_seed, client_seed
   ├── config/market.default.json  ─► MarketSimulator(config, seed).run() ─► MarketPath (504 MarketDays)
   └── config/clients.default.json ─► generate_clients(config, universe, seed) ─► 50 ClientAccounts
                                                       │
            Phase 1 ExecutionEngine ◄── policies, cash portfolios, daily snapshots, daily universe
```
Try it:
```bash
PYTHONPATH=src python -m wealthpilot.datagen                         # default scenario
PYTHONPATH=src python -m wealthpilot.datagen --market-seed 2 --client-seed 2 --clients
```

## The market (`src/wealthpilot/market/`)
22 instruments in 6 asset classes (cash equivalents, bonds, equities, commodities, real estate, alternatives) over **504 trading days** (2 × 252).

| Real-world behaviour | How it is simulated |
|---|---|
| Markets have moods | **Regimes** (calm, normal, stressed, crisis) follow a Markov chain; each changes drift and volatility |
| Turbulent days cluster | **GARCH(1,1)**: today's variance depends on yesterday's shock. Squared returns are positively autocorrelated (tested) |
| Extreme days happen more often than a bell curve predicts | **Student-t** shocks (5 degrees of freedom), excess kurtosis > 1 (tested) |
| Stocks move together | **One-factor model**: `return = alpha + beta × market + own noise`. In a crash, high-beta assets fall most and T-bills don't move (tested) |
| Crashes and rallies | Scheduled from the seed; at least one of each is guaranteed |
| Sometimes you can't sell | **Liquidity shocks**: days-to-liquidate ×10 for some instruments, plus possible trading halts |
| Data feeds are imperfect | **Missing quotes** and **stale quotes** (an older price with its old date) |

Three details worth knowing for the defence session:
- **True price vs published quote.** `MarketDay.true_prices` is reality, used later for performance. `MarketDay.snapshot` is what traders see, and may be missing or stale. The Phase 1 gate only accepts a *fresh* quote for the traded symbol, so trades never fill on bad data.
- **Separate random streams** for returns, regimes, events and data quality. Making the data dirtier does *not* change the price path (tested), so experiments stay comparable.
- **Floats for the model, Decimal for money.** The randomness is simulated in float; every published price is rounded to the cent as an exact `Decimal` and floored at 0.01.

## The clients (`src/wealthpilot/clients/`)
The config holds **archetypes with ranges, not profiles**. For example, "balanced" means risk tolerance 3–4, horizon 4–15 years and an equity cap of 35–65%. Each client:
1. Gets its own random stream (client `i` is identical whether you make 10 or 50 clients).
2. Is assigned an archetype and a liquidity need (high, medium or low) **once**, by weight.
3. Has every number drawn from the archetype's ranges, plus random ESG exclusions (tobacco, energy) and sometimes a restricted stock.
4. Must pass a **feasibility check**: at least 3 instruments it is allowed to buy (judged by the *same* suitability code the gate uses) and enough capacity to invest at least 60% within all caps. It must also differ from every other client. Otherwise its details are redrawn within the same archetype.
5. Starts **all in cash**, so nobody is in breach on day 0.

## Phase 1 compatibility
- `ExecutionEngine.update_universe()` gives the gate and the post-trade checker the same daily instrument view, for example when a liquidity shock makes an instrument temporarily unsuitable for clients who need quick access to cash. No rule was changed or relaxed.
- The integration test runs **50 generated clients × 504 days** (25,200 orders per scenario, 3 scenarios) through the unchanged gate. Every fill is re-verified, nothing fills on missing, stale or halted data, and the engine never halts.

## Tests added
| File | Focus |
|---|---|
| `unit/test_market_config.py` | 30 malformed configs (bad probabilities, non-stationary GARCH, bad transition matrices, unknown asset classes...) rejected at load time |
| `unit/test_market_simulator.py` | 504 days, determinism, seed sensitivity, volatility clustering, fat tails, crash mechanics, liquidity shocks, missing and stale rates, extreme volatility, short horizons |
| `unit/test_client_generator.py` | 50 distinct and feasible clients, ranges respected, diversity, no archetype bias, impossible configs fail with a clear error |
| `invariants/test_datagen_properties.py` | Hypothesis over random seeds *and* perturbed configs: prices always positive and finite, quotes never from the future, every client feasible, generated data always consumable by the gate |
| `integration/test_phase1_compat.py` | Full 504-day horizon through the Phase 1 engine for 3 seed pairs |
