"""WealthPilot AI dashboard (Streamlit).

    make dashboard-install    # once: pip install --require-hashes -r requirements-dashboard.lock
    make dashboard            # streamlit run dashboard/app.py

This file is presentation only. Every portfolio decision is made by the existing engine:
    input -> wealthpilot.datasets (validation) -> wealthpilot.service.run -> Orchestrator / agents
    -> PreTradeGate -> ExecutionEngine -> PostTradeInvariantChecker -> AuditTrail -> wealthpilot.views
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:  # allow `streamlit run dashboard/app.py` without PYTHONPATH
    sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from wealthpilot import service, views  # noqa: E402
from wealthpilot.config import DEFAULT_SCENARIO, Scenario  # noqa: E402
from wealthpilot.datasets import SCHEMAS, parse_upload, validate_dataset  # noqa: E402
from wealthpilot.datasets.templates import blank_template  # noqa: E402
from wealthpilot.market import MarketSimulator  # noqa: E402

EXAMPLES = ROOT / "examples"
PAGES = ["Overview", "Data Input", "Portfolio Analytics", "Compliance Monitoring", "Audit Trail"]
KIND_LABEL = {"clients": "Client profiles", "holdings": "Existing portfolios (holdings + cash)",
              "market": "Market data (prices)", "instruments": "Instrument list (optional)"}
MODE_LABEL = {"synthetic": "Synthetic sample data (existing generator)",
              "uploaded": "Uploaded dataset (clients, holdings and market data)",
              "clients_with_synthetic_market": "My clients + synthetic market"}
AUDIT_ROW_LIMIT = 5000

st.set_page_config(page_title="WealthPilot AI", page_icon=":material/monitoring:", layout="wide")
ss = st.session_state
for key, default in (("prepared", None), ("pending", None), ("outcomes", None), ("run_error", None),
                     ("run_seconds", None), ("strategy_view", None), ("flash", None)):
    ss.setdefault(key, default)


@st.cache_resource(show_spinner=False)
def default_scenario() -> Scenario:
    return Scenario.load(DEFAULT_SCENARIO)


def _money(x: float) -> str:
    return f"{x:,.0f}"


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.2f}%"


def _reset_results() -> None:
    ss.outcomes, ss.run_error, ss.run_seconds, ss.strategy_view = None, None, None, None


def _time_index(path, n: int) -> pd.Index:
    """Numeric/date x-axis (string labels would be sorted alphabetically by the chart)."""
    dates = getattr(path, "dates", None)
    if dates:
        return pd.DatetimeIndex(pd.to_datetime([str(d) for d in dates[:n]]), name="date")
    return pd.RangeIndex(n, name="trading day")


def current_outcome():
    if not ss.outcomes:
        return None
    names = [o.strategy for o in ss.outcomes]
    pick = ss.strategy_view if ss.strategy_view in names else names[0]
    return next(o for o in ss.outcomes if o.strategy == pick)


# ----------------------------------------------------------------------------- sidebar

def sidebar() -> str:
    st.sidebar.title("WealthPilot AI")
    st.sidebar.caption("Autonomous multi-client portfolio management with fail-closed compliance")
    page = st.sidebar.radio("Page", PAGES, key="page")
    st.sidebar.divider()
    p = ss.prepared
    if p is None:
        st.sidebar.info("No data loaded. Use **Load Sample Data** (below) or the **Data Input** page.")
    else:
        st.sidebar.markdown(f"**Data:** {MODE_LABEL[p.source]}  \n**Clients:** {len(p.accounts)} · "
                            f"**Trading days:** {len(p.path)}")
    if st.sidebar.button("Load Sample Data", icon=":material/dataset:", use_container_width=True,
                         help="The reproducible default: 50 clients x 504 trading days from the existing generator"):
        load_sample()
    baseline = st.sidebar.checkbox("Also run the buy-and-hold baseline", value=True,
                                   help="Same clients and prices, no rebalancing: for comparison")
    if st.sidebar.button("Run Simulation", type="primary", icon=":material/play_arrow:",
                         use_container_width=True, disabled=p is None):
        run_simulation(baseline)
    if ss.outcomes and len(ss.outcomes) > 1:
        if ss.strategy_view not in [o.strategy for o in ss.outcomes]:
            ss.strategy_view = ss.outcomes[0].strategy  # show which result is displayed
        st.sidebar.radio("Results shown for", [o.strategy for o in ss.outcomes], key="strategy_view",
                         format_func=lambda s: {"adaptive": "WealthPilot agents", "buy_and_hold": "Buy-and-hold baseline"}[s])
    return page


def load_sample(market_seed: int | None = None, client_seed: int | None = None) -> None:
    with st.spinner("Generating the synthetic market and clients with the existing generators..."):
        ss.prepared = service.load_sample(market_seed=market_seed, client_seed=client_seed)
    ss.pending = None
    _reset_results()
    ss.flash = (f"Synthetic sample loaded ({len(ss.prepared.accounts)} clients x {len(ss.prepared.path)} days, "
                f"seeds {ss.prepared.reproduce['market_seed']}/{ss.prepared.reproduce['client_seed']}). "
                "Click **Run Simulation** in the sidebar.")
    st.rerun()  # redraw the sidebar so Run Simulation is enabled immediately


def run_simulation(baseline: bool) -> None:
    _reset_results()
    p = ss.prepared
    t0 = time.perf_counter()
    with st.status("Running the WealthPilot engine...", expanded=True) as status:
        try:
            status.write(f"Input: {MODE_LABEL[p.source]} - {len(p.accounts)} clients, {len(p.path)} trading days "
                         "(validated before this step)")
            ss.outcomes = service.run(p, baseline=baseline, on_stage=status.write)
            ss.run_seconds = time.perf_counter() - t0
            safe = all(o.safe for o in ss.outcomes)
            status.update(label=f"Simulation finished in {ss.run_seconds:.1f}s - "
                                + ("all safety checks passed" if safe else "SAFETY FAILURE"),
                          state="complete" if safe else "error", expanded=False)
        except Exception as exc:  # shown to the user instead of crashing the app
            ss.outcomes = None
            ss.run_error = f"{type(exc).__name__}: {exc}"
            status.update(label="The simulation could not complete", state="error")
            status.write(ss.run_error)


# ---------------------------------------------------------------------------- overview

def page_overview() -> None:
    st.title("WealthPilot AI")
    st.markdown("Autonomous multi-client portfolio management & compliance intelligence. Deterministic agents "
                "propose orders; **every order** passes the pre-trade compliance gate, the execution engine and an "
                "independent post-trade invariant check, and every step is written to a SHA-256 hash-chained audit "
                "trail. No external AI service is called.")
    p = ss.prepared
    c1, c2, c3 = st.columns(3)
    c1.metric("Data input mode", "none" if p is None else {"synthetic": "Synthetic", "uploaded": "Uploaded",
                                                           "clients_with_synthetic_market": "Clients + synthetic"}[p.source])
    c2.metric("Clients", "-" if p is None else len(p.accounts))
    c3.metric("Trading days", "-" if p is None else len(p.path))
    if p is not None and p.reproduce:
        with st.expander("Reproduce this input"):
            st.json(p.reproduce)
    if ss.run_error:
        st.error(f"The last run failed: {ss.run_error}")
    o = current_outcome()
    if o is None:
        st.info("**Simulation status:** not run yet. 1) Load data (sidebar **Load Sample Data**, or the **Data "
                "Input** page). 2) Click **Run Simulation** in the sidebar.")
        return
    ov = views.overview(o.result, p.path, o.audit_verified, o.safety_failures)
    if o.safe:
        st.success(f"**Simulation status: completed ({o.strategy}) in {ss.run_seconds:.1f}s.** No executed trade "
                   "created or worsened a compliance breach; the engine did not halt; the audit chain verified.")
    else:
        st.error("**SAFETY FAILURE.** " + " | ".join(o.safety_failures))
    a, b, c, d = st.columns(4)
    a.metric("Total portfolio value (start)", _money(ov["total_value_start"]))
    b.metric("Total portfolio value (end)", _money(ov["total_value_end"]),
             delta=f"{(ov['total_value_end'] / ov['total_value_start'] - 1) * 100:.2f}%" if ov["total_value_start"] else None)
    c.metric("Executed trades", f"{ov['orders_filled']:,}")
    d.metric("Rejected orders", f"{ov['orders_rejected']:,}", help="Rejected by the pre-trade gate (nothing changed)")
    st.subheader("Compliance summary")
    a, b, c, d = st.columns(4)
    a.metric("Breaches CREATED by trades", ov["trade_created_breach_client_days"], help="client-days, at true prices")
    b.metric("Breaches WORSENED by trades", ov["trade_worsened_breach_client_days"], help="client-days, at true prices")
    c.metric("Passive (market-driven) breaches", ov["passive_breach_client_days"],
             help="client-days a limit was over its cap at the start of the day because prices moved - not a trade")
    d.metric("Audit chain", "verified" if ov["audit_verified"] else "FAILED", help=f"{ov['audit_events']:,} events")
    st.caption(f"Stale-price policy: **{ov['stale_holdings_policy']}** (no trade while a holding lacks a fresh price): "
               f"{ov['client_days_frozen_unverifiable']:,} of {ov['client_days']:,} client-days were frozen.")


# --------------------------------------------------------------------------- data input

def page_data_input() -> None:
    st.title("Data Input")
    tab_sample, tab_upload, tab_templates = st.tabs(["Synthetic sample data", "Upload your data", "Templates & schemas"])
    with tab_sample:
        sample_section()
    with tab_upload:
        upload_section()
    with tab_templates:
        templates_section()


def sample_section() -> None:
    sc = default_scenario()
    st.markdown("The default, reproducible demonstration uses the project's existing generators: "
                f"**{sc.clients.n_clients} clients x {sc.market.trading_days} trading days**, "
                f"{len(sc.market.assets)} instruments. The same seeds give byte-identical results to `make run`.")
    c1, c2 = st.columns(2)
    m = c1.number_input("Market seed", value=sc.market_seed, step=1, format="%d")
    cs = c2.number_input("Client seed", value=sc.client_seed, step=1, format="%d")
    if st.button("Load Sample Data", type="primary", icon=":material/dataset:", key="load_sample_main"):
        load_sample(int(m), int(cs))
    if ss.prepared is not None and ss.prepared.source == "synthetic":
        st.markdown("**Currently loaded (reproduce with):**")
        st.json(ss.prepared.reproduce)


def upload_section() -> None:
    st.markdown("Upload **CSV or JSON** files that follow the templates. Nothing runs until the files are "
                "validated, you have reviewed the preview, and you confirm.")
    market_mode = st.radio("Market data", ["Upload market data", "Use the synthetic market (My Clients + Synthetic Market)"],
                           horizontal=True)
    synthetic_market = market_mode.startswith("Use")
    files = {}
    cols = st.columns(2)
    kinds = ["clients", "holdings"] + ([] if synthetic_market else ["market", "instruments"])
    for i, kind in enumerate(kinds):
        files[kind] = cols[i % 2].file_uploader(KIND_LABEL[kind], type=["csv", "json"], key=f"up_{kind}")
    c1, c2 = st.columns(2)
    if c1.button("Validate uploaded files", icon=":material/fact_check:"):
        if not files["clients"] or not files["holdings"] or (not synthetic_market and not files.get("market")):
            st.error("Client profiles and holdings are required" + ("" if synthetic_market else ", and market data") + ".")
        else:
            inputs = {k: (f.name, f.getvalue()) for k, f in files.items() if f is not None}
            ss.pending = validate_inputs(inputs, synthetic_market)
    if c2.button("Validate the bundled example dataset", icon=":material/folder_open:",
                 help="8 clients, 126 trading days, from examples/ (CSV)"):
        inputs = {k: (f"sample_{k}.csv", (EXAMPLES / f"sample_{k}.csv").read_bytes())
                  for k in (["clients", "holdings"] + ([] if synthetic_market else ["market", "instruments"]))}
        ss.pending = validate_inputs(inputs, synthetic_market)
    if ss.pending is not None:
        preview(ss.pending)


def validate_inputs(inputs: dict[str, tuple[str, bytes]], synthetic_market: bool) -> dict:
    sc = default_scenario()
    tables = {k: parse_upload(k, name, data) for k, (name, data) in inputs.items()}
    synth = MarketSimulator(sc.market, sc.market_seed).run() if synthetic_market else None
    res = validate_dataset(tables["clients"], tables["holdings"], market=tables.get("market"),
                           instruments=tables.get("instruments"), default_universe=sc.market.universe,
                           synthetic_path=synth)
    return {"result": res, "tables": tables, "files": {k: n for k, (n, _) in inputs.items()},
            "market_seed": sc.market_seed if synthetic_market else None}


def preview(pending: dict) -> None:
    res = pending["result"]
    st.subheader("Preview & validation")
    rows = []
    for kind, t in pending["tables"].items():
        rows.append({"file": KIND_LABEL[kind], "name": t.filename, "records": len(t.rows),
                     "columns": ", ".join(t.columns),
                     "missing required columns": ", ".join(c.name for c in SCHEMAS[kind] if c.required and c.name not in t.columns) or "-",
                     "errors": sum(1 for i in res.issues if i.file == kind and i.severity == "error")})
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    e, w, n = len(res.errors), len(res.warnings), len(res.notices)
    if res.ok:
        st.success(f"Validation passed: {res.counts['clients']} clients, {res.counts['holdings']} holdings, "
                   f"{res.counts['instruments']} instruments, {res.counts['trading_days']} trading days. "
                   f"{w} warning(s), {n} notice(s).")
    else:
        st.error(f"Validation failed with {e} error(s). Fix them and validate again; nothing has been run.")
    if res.issues:
        df = pd.DataFrame([i.as_dict() for i in res.issues])
        df["row"] = df["row"].astype("Int64").astype("string").fillna("")  # blank instead of "None"
        df["column"] = df["column"].fillna("")
        order = {"error": 0, "warning": 1, "notice": 2}
        df = df.sort_values(by="severity", key=lambda s: s.map(order), kind="stable")
        st.dataframe(df, hide_index=True)
    for kind, t in pending["tables"].items():
        with st.expander(f"First rows of {t.filename}"):
            st.dataframe(pd.DataFrame([r.values for r in t.rows[:20]]), hide_index=True)
    if not res.ok:
        return
    if res.pre_run_breaches:
        st.warning("Clients that start over a limit (counted as passive breaches, corrected by the agents "
                   "through the gate): " + ", ".join(f"{c} ({', '.join(b)})" for c, b in res.pre_run_breaches.items()))
    confirmed = st.checkbox("I have reviewed the preview, validation results and warnings")
    if st.button("Use this dataset", type="primary", disabled=not confirmed, icon=":material/check:"):
        sc = default_scenario()
        repro = {"source": res.mode, "files": pending["files"], **res.counts}
        if pending["market_seed"] is not None:
            repro["synthetic_market_seed"] = pending["market_seed"]
        ss.prepared = service.Prepared(res.mode, res.path, res.accounts, sc.strategy, repro)
        ss.pending = None
        _reset_results()
        ss.flash = "Dataset confirmed. Click **Run Simulation** in the sidebar."
        st.rerun()  # redraw the sidebar so Run Simulation is enabled immediately


def templates_section() -> None:
    st.markdown("Templates mirror the engine's own data models. Weights are **fractions of NAV** (0.10 = 10%). "
                "A blank `limit_<asset class>` means that asset class is **not permitted** for the client. "
                "Columns marked *reference only* are accepted but **not used by the engine**.")
    for kind in ("clients", "holdings", "market", "instruments"):
        st.markdown(f"**{KIND_LABEL[kind]}**")
        st.dataframe(pd.DataFrame([{"column": c.name, "required": "yes" if c.required else "no",
                                    "used by engine": "yes" if c.used_by_engine else "reference only",
                                    "description": c.description} for c in SCHEMAS[kind]]), hide_index=True)
        a, b, c, d = st.columns(4)
        a.download_button("Template (CSV)", blank_template(kind, "csv"), f"{kind}_template.csv", "text/csv", key=f"tc_{kind}")
        b.download_button("Template (JSON)", blank_template(kind, "json"), f"{kind}_template.json",
                          "application/json", key=f"tj_{kind}")
        c.download_button("Example (CSV)", (EXAMPLES / f"sample_{kind}.csv").read_bytes(), f"sample_{kind}.csv",
                          "text/csv", key=f"ec_{kind}")
        d.download_button("Example (JSON)", (EXAMPLES / f"sample_{kind}.json").read_bytes(), f"sample_{kind}.json",
                          "application/json", key=f"ej_{kind}")


# ----------------------------------------------------------------------- analytics

def _need_results():
    o = current_outcome()
    if o is None:
        st.info("Run a simulation first (sidebar: **Load Sample Data**, then **Run Simulation**).")
    return o


def page_analytics() -> None:
    st.title("Portfolio Analytics")
    o = _need_results()
    if o is None:
        return
    r, path = o.result, ss.prepared.path
    nav = views.nav_series(r)
    idx = _time_index(path, len(nav["TOTAL"]))
    st.caption("Values are measured at true market prices (for uploaded data: the observed prices). "
               f"Showing: **{o.strategy}**.")
    total = pd.DataFrame({"Total portfolio value": nav["TOTAL"]}, index=idx)
    c1, c2 = st.columns(2)
    c1.markdown("**Portfolio value over time (all clients)**")
    c1.line_chart(total)
    c2.markdown("**Drawdown of the total portfolio**")
    c2.area_chart(pd.DataFrame({"Drawdown": views.drawdown(nav["TOTAL"])}, index=idx))

    clients = sorted(r.series)
    pick = st.multiselect("Compare clients (value indexed to 100 at the start)", clients, default=clients[:5])
    if pick:
        st.line_chart(pd.DataFrame({c: [v / nav[c][0] * 100 for v in nav[c]] for c in pick},
                                   index=idx))

    st.subheader("Allocation at the end of the run")
    by = st.radio("Group by", ["asset_class", "sector", "symbol"], horizontal=True,
                  format_func=lambda x: x.replace("_", " "))
    alloc = views.final_allocation(r, path, by)
    agg = pd.DataFrame(views.aggregate_allocation(alloc)).set_index("group")
    c1, c2 = st.columns(2)
    c1.markdown("**All clients combined (weight)**")
    c1.bar_chart(agg["weight"])
    c2.markdown("**Per client (weight)**")
    c2.dataframe(pd.DataFrame(alloc).pivot_table(index="client", columns="group", values="weight", fill_value=0.0)
                 .style.format("{:.1%}"))

    st.subheader("Cash allocation over time")
    cw = views.cash_weight_series(r)
    st.line_chart(pd.DataFrame({"Average cash weight": [sum(x) / len(x) for x in zip(*cw.values())]},
                               index=idx))

    st.subheader("Returns and risk per client")
    df = pd.DataFrame(views.client_table(r, ss.prepared.accounts))
    fmt = {k: "{:.2%}" for k in ("ann_return", "ann_vol", "max_drawdown", "avg_cash_weight")}
    fmt.update({"sharpe": "{:.2f}", "turnover": "{:.2f}", "vol_to_budget": "{:.2f}", "nav_start": "{:,.0f}",
                "nav_end": "{:,.0f}"})
    st.dataframe(df.style.format(fmt, na_rep="n/a"), hide_index=True)
    st.caption("Annualised with 252 trading days per year. Sharpe uses the configured risk-free rate.")


# ---------------------------------------------------------------------- compliance

def page_compliance() -> None:
    st.title("Compliance Monitoring")
    o = _need_results()
    if o is None:
        return
    r = o.result
    ov = views.overview(r, ss.prepared.path, o.audit_verified, o.safety_failures)
    dec = pd.DataFrame(views.decisions(r))
    approved = int((dec["verdict"] == "approved").sum()) if len(dec) else 0
    rejected = int((dec["verdict"] == "rejected").sum()) if len(dec) else 0

    st.subheader("Verification status")
    a, b, c, d = st.columns(4)
    a.metric("Overall", ov["status"])
    b.metric("Engine halted", "yes" if ov["engine_halted"] else "no", help="Post-trade invariant violation kill switch")
    c.metric("Audit chain", "verified" if ov["audit_verified"] else "FAILED")
    d.metric("Breach increases at the system's own valuation", ov["trade_breach_client_days_system_view"])
    if o.safety_failures:
        st.error("\n".join(f"- {f}" for f in o.safety_failures))

    st.subheader("Breaches caused by trades")
    a, b = st.columns(2)
    a.metric("Client-days a trade CREATED a breach", ov["trade_created_breach_client_days"])
    b.metric("Client-days a trade WORSENED a breach", ov["trade_worsened_breach_client_days"])
    st.caption("Measured after each client's trades, at true prices, against the state just before them.")

    with st.container(border=True):
        st.subheader("Passive (market-driven) breaches - not caused by trades")
        a, b, c = st.columns(3)
        a.metric("Client-days over a limit at start of day", ov["passive_breach_client_days"])
        b.metric("Clients affected", ov["clients_with_passive_breach"])
        c.metric("Longest episode (days)", ov["longest_passive_breach_days"])
        st.caption("Prices moved a portfolio over a cap overnight. The agents may only reduce such a breach; the gate "
                   "rejects any trade that would create or increase one. While a holding has no fresh price the client "
                   f"is frozen (fail-closed): {ov['client_days_frozen_unverifiable']:,} client-days.")
        st.dataframe(pd.DataFrame(views.breach_table(r)), hide_index=True)

    st.subheader("Approved and rejected orders")
    a, b = st.columns(2)
    a.metric("Approved by the gate", f"{approved:,}")
    b.metric("Rejected", f"{rejected:,}")
    reasons = pd.DataFrame(views.rejection_reasons(r))
    if len(reasons):
        st.markdown("**Rejection reasons (failed rule codes)**")
        st.bar_chart(reasons.set_index("rule")["count"])
    verdict = st.radio("Show", ["rejected", "approved", "all"], horizontal=True)
    show = dec if verdict == "all" or not len(dec) else dec[dec["verdict"] == verdict]
    st.dataframe(show, hide_index=True)
    if r.trade_breach_log:
        st.error("Trade-caused breach events")
        st.dataframe(pd.DataFrame(r.trade_breach_log), hide_index=True)


# --------------------------------------------------------------------------- audit

def page_audit() -> None:
    st.title("Audit Trail")
    o = _need_results()
    if o is None:
        return
    r = o.result
    a, b, c = st.columns(3)
    a.metric("Chain verification", "verified" if o.audit_verified else "FAILED")
    b.metric("Events", f"{len(r.engine.audit):,}")
    c.metric("Head hash", r.engine.audit.head[:16] + "...")
    st.caption(f"{o.audit_message}. The trail was written to JSONL, re-loaded and every SHA-256 link re-checked. "
               "Approval tokens and the gate's signing key are never written to the trail.")
    st.download_button("Download audit trail (JSONL)", o.audit_jsonl, f"audit_{o.strategy}.jsonl",
                       "application/x-ndjson", icon=":material/download:")
    kinds = sorted({e.kind for e in r.engine.audit.events})
    f1, f2, f3 = st.columns([2, 1, 2])
    pick = f1.multiselect("Event types", kinds, default=[k for k in ("DECISION", "FILL") if k in kinds])
    client = f2.selectbox("Client", ["(all)"] + sorted(r.series))
    last = max(e.day for e in r.engine.audit.events)
    lo, hi = f3.slider("Days", 0, max(last, 1), (0, max(last, 1)))
    rows = views.audit_rows(r, set(pick) or None, None if client == "(all)" else client, lo, hi)
    st.caption(f"{len(rows):,} matching events" + (f"; showing the first {AUDIT_ROW_LIMIT:,}" if len(rows) > AUDIT_ROW_LIMIT else ""))
    st.dataframe(pd.DataFrame(rows[:AUDIT_ROW_LIMIT]), hide_index=True)
    seq = st.number_input("Event details: sequence number", 0, len(r.engine.audit) - 1,
                          value=rows[0]["seq"] if rows else 0)
    st.json(views.audit_event(r, int(seq)))


def main() -> None:
    page = sidebar()
    if ss.flash:
        st.success(ss.flash)
        ss.flash = None
    {"Overview": page_overview, "Data Input": page_data_input, "Portfolio Analytics": page_analytics,
     "Compliance Monitoring": page_compliance, "Audit Trail": page_audit}[page]()


main()
