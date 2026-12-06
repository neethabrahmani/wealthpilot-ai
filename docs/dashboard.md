# WealthPilot AI dashboard

An optional, interactive front end for the existing engine. It adds **no** portfolio, risk,
suitability, compliance or execution logic of its own:

```
Dashboard -> input validation (wealthpilot.datasets) -> wealthpilot.service.run
          -> Orchestrator + agents -> PreTradeGate -> ExecutionEngine -> PostTradeInvariantChecker
          -> AuditTrail (written to JSONL, re-loaded, re-verified) -> safety checks (same as the CLI)
          -> read-only tables (wealthpilot.views) -> Dashboard
```

The command-line workflow (`make run`, Docker) is unchanged and does not need the dashboard.

## 1. Setup and launch
Python 3.12 or 3.13.
```bash
python3 -m venv .venv && . .venv/bin/activate
make dashboard-install     # pip install --require-hashes -r requirements-dashboard.lock
make dashboard             # then open http://localhost:8501
```
`requirements-dashboard.lock` pins Streamlit 1.68.0 and every dependency with SHA-256 hashes. It is a
superset of `requirements.lock` (it also contains pytest and Hypothesis), so one install covers
`make test` and `make test-dashboard`.

## 2. Two ways to provide data
### A. Synthetic sample data (default, reproducible)
Sidebar **Load Sample Data** (or *Data Input → Synthetic sample data*, where the seeds can be
changed). It uses the existing generators: 50 clients × 504 trading days, seeds 20261206 / 50.
The page shows the seeds and the equivalent CLI command. With the same seeds, the result is the same
computation as `make run`: same fills, same rejections, same audit head hash. This is checked by a test.

### B. Upload your own files (*Data Input → Upload your data*)
| File | Required | Notes |
|---|---|---|
| Client profiles | yes | one row/object per client |
| Existing portfolios | yes | holdings plus exactly one `CASH` row per client |
| Market data | yes, unless you choose the synthetic market | one row per (date, symbol) |
| Instrument list | optional | replaces the default 22 instruments in `config/market.default.json` |

**My Clients + Synthetic Market:** choose *Use the synthetic market* to upload only clients and
holdings. Prices then come from the existing market simulator (default market seed); symbols must
be from its 22 instruments.

Steps:
1. Upload the files, or click **Validate the bundled example dataset** (8 clients, 126 days).
2. Review the **preview**: records per file, missing required columns, every error, warning and
   notice (with file, row and column), the first rows of each file, and clients that start over a limit.
3. Tick **I have reviewed...** and click **Use this dataset**. Nothing runs before this confirmation,
   and nothing can be confirmed while there are errors.
4. Click **Run Simulation** in the sidebar. A status box lists each step as it happens.

## 3. Input schemas
The full, always-current schema (with descriptions) is on *Data Input → Templates & schemas*. Blank
templates and the example dataset can be downloaded there, and they are also in `examples/`. Every
upload is finally built through the engine's own validating models (`ClientPolicy`, `Portfolio`,
`Instrument`), so an upload can never express something the engine cannot enforce.

**Client profiles** (`ClientPolicy`). Weights are fractions of NAV (`0.10` = 10%).
`client_id`, `objective` (capital_preservation, income, balanced, growth, aggressive_growth),
`risk_tolerance` (1-5), `horizon_years`, `max_liquidity_days` (liquidity requirement),
`max_position_weight`, `max_sector_weight`, `min_cash_weight`; optional: `max_order_weight` (default 0.20),
`limit_equity`, `limit_bond`, `limit_cash_equivalent`, `limit_commodity`, `limit_real_estate`,
`limit_alternative` (blank or absent = asset class **not permitted**; at least one limit column is
required), `allow_complex_products`, `excluded_sectors` and `excluded_symbols` (separated by `;`),
`trading_suspended`, `segment` (label for grouping only).

**Existing portfolios** (`Portfolio`): `client_id`, `symbol`, `quantity` (whole units > 0; for the
`CASH` row the cash amount, >= 0, max 2 decimals); optional `avg_purchase_price`.

**Market data**: `date` (YYYY-MM-DD), `symbol`, `price` (> 0); optional `liquidity_days`, `volume`.
Each distinct date is one trading day. A missing (date, symbol) row means *no quote that day*.
Every symbol needs a price on the first date.

**Instruments** (`Instrument`): `symbol`, `asset_class`, `sector`, `risk_rating` (1-5), `liquidity_days`;
optional `complex_product`, `min_horizon_years`.

**JSON** uses the same fields: `{"clients": [...]}` (with `asset_class_limits` as an object and the
exclusions as lists), `{"portfolios": [{"client_id", "cash", "positions": [{"symbol", "quantity"}]}]}`,
`{"prices": [...]}`, `{"instruments": [...]}`. See `examples/*.json`.

**Accepted but not used by the engine:** `volume`, `avg_purchase_price` and `segment` are validated
and shown, and a notice says they are not used. The engine has no volume model and no cost basis.

### What validation checks
Rejected (errors):
- file type, size, encoding and malformed CSV/JSON;
- missing or unrecognised columns;
- missing values and wrong types (numbers, integers, booleans, dates, enumerations, 0-1 weights);
- duplicate client ids, holdings, prices or `CASH` rows;
- unknown symbols (in market data, holdings and exclusions);
- non-positive or non-finite prices; zero, negative or fractional quantities;
- negative cash, or cash with more than 2 decimals;
- holdings or `CASH` rows for clients not in the profiles, and clients without a `CASH` row;
- a held symbol with no market data, or a symbol with no price on the first date;
- fewer than 2 trading dates; a client with zero net asset value.

Allowed, with a warning that explains the consequence:
- missing prices on later days: those clients are frozen (fail-closed) until a fresh price arrives;
- short histories;
- holdings the client may not buy: the agents sell them through the normal gate;
- portfolios that start over a limit: counted as **passive** breaches and corrected through the gate;
- clients with no suitable instrument.

## 4. Reading the results
- **Overview:** status, clients, days, total value at start and end, executed and rejected orders,
  and the compliance summary.
- **Portfolio Analytics:** total value and drawdown over time, client comparison (indexed to 100),
  allocation at the end by asset class, sector or symbol (combined and per client), average cash
  weight over time, and returns and risk per client (annualised with 252 days).
- **Compliance Monitoring:**
  - verification status (overall status, engine halt, audit chain, breach increases at the
    system's own valuation);
  - breaches **created** and **worsened by trades**;
  - a separate, labelled box for **passive (market-driven) breaches**, which prices caused and no
    trade did;
  - every approved and rejected order with the failed rule codes, and a chart of rejection reasons.
- **Audit Trail:**
  - chain verification and the head hash;
  - filters by event type, client and day, with the details of any event;
  - download of the JSONL trail, which `make verify` can also check.
  - Approval tokens and the gate's signing key are never written to the trail (checked by a test).
- With the baseline enabled, the sidebar switches the shown results between the WealthPilot agents
  and buy-and-hold.

## 5. Testing
```bash
make test-dashboard        # tests/datasets (63) + tests/dashboard (4, Streamlit AppTest)
make test                  # everything; dashboard tests skip if Streamlit is not installed
```

## 6. Known limitations
- **Uploaded data has no hidden "true" price.** Synthetic runs measure breaches at true prices the
  agents never see. For uploads, the truth *is* the observed price (on a day without a quote, the last
  observed price, for metrics only). The safety guarantees themselves (gate + post-trade checker) are
  identical, but a "hidden price jump" is not modelled.
- **Several limits breached at once can block corrections.** The existing gate never lets a trade
  worsen any breach. If a portfolio starts with two or more positions over their caps, each corrective
  sell pays a fee that slightly raises the other over-cap weights, so the gate rejects it. The run stays
  safe, but that client cannot be corrected by single orders (pinned by
  `test_portfolio_starting_with_several_breaches_stays_safe_known_liveness_limit`). This is a property
  of the existing engine. The dashboard does not relax it.
- **Calendar:** each distinct date is one trading day, and gaps between dates are not modelled.
  Annualisation assumes 252 days a year.
- **Not modelled:** volume, cost basis and taxes.
- **Upload limits:** 25 MB and 500,000 rows per file.
- **Uploaded instruments** need their risk rating, liquidity, complexity and minimum horizon: suitability depends on them.
- **One session, one run:** results live in the browser session. A 50 × 504 run takes about 16 s
  for the system and about 24 s with the baseline, measured on the development machine.
- **The Docker image** contains the CLI only. The dashboard runs from a local Python environment.
