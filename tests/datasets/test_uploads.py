"""Uploaded datasets: parsing, validation, conversion, and safety through the unchanged engine.

Covers: synthetic sample loading, valid CSV/JSON, missing columns, bad types, duplicate ids, unknown
symbols, bad prices/quantities, inconsistent client references, dashboard->engine integration,
compliance with uploads, audit verification and determinism.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from sim_oracle import true_price_worsenings, verify_run
from wealthpilot import service, views
from wealthpilot.audit import AuditIntegrityError, AuditTrail
from wealthpilot.config import Scenario
from wealthpilot.datasets import CASH_SYMBOL, parse_upload, validate_dataset
from wealthpilot.datasets.templates import blank_template, sample_dataset, to_csv, to_json
from wealthpilot.market import MarketSimulator
from wealthpilot.simulation import Orchestrator

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
SCEN = Scenario.load()
UNIVERSE = SCEN.market.universe


def _rows(kind: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO((EXAMPLES / f"sample_{kind}.csv").read_text())))


def _csv(kind: str, rows: list[dict[str, str]], drop: tuple[str, ...] = ()) -> bytes:
    cols = [c for c in rows[0] if c not in drop]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def _validate(clients=None, holdings=None, market=None, fmt="csv", synthetic=False, instruments=None):
    def table(kind, rows):
        if isinstance(rows, bytes):
            return parse_upload(kind, f"{kind}.{fmt}", rows)
        rows = rows if rows is not None else _rows(kind)
        data = _csv(kind, rows) if fmt == "csv" else to_json(kind, rows).encode()
        return parse_upload(kind, f"{kind}.{fmt}", data)
    synth = MarketSimulator(SCEN.market, SCEN.market_seed).run() if synthetic else None
    return validate_dataset(table("clients", clients), table("holdings", holdings),
                            market=None if synthetic else table("market", market),
                            instruments=table("instruments", instruments) if instruments is not None else None,
                            default_universe=UNIVERSE, synthetic_path=synth)


def _messages(res) -> str:
    return "\n".join(f"{i.severity}|{i.file}|{i.row}|{i.column}|{i.message}" for i in res.issues)


# ------------------------------------------------------------ 1. synthetic sample

def test_load_sample_uses_existing_generators_unchanged():
    p = service.load_sample()
    path, accounts = SCEN.build()
    assert p.source == "synthetic" and len(p.accounts) == 50 and len(p.path) == 504
    assert [a.policy for a in p.accounts] == [a.policy for a in accounts]
    assert [a.initial_portfolio for a in p.accounts] == [a.initial_portfolio for a in accounts]
    assert p.reproduce["market_seed"] == 20261206 and p.reproduce["client_seed"] == 50
    assert p.path.days[-1].true_prices == path.days[-1].true_prices


def test_load_sample_with_other_seeds_is_reproducible():
    a, b = service.load_sample(market_seed=7, client_seed=11), service.load_sample(market_seed=7, client_seed=11)
    assert [x.policy for x in a.accounts] == [x.policy for x in b.accounts]
    assert a.reproduce["cli"] == 'make run SEEDS="--market-seed 7 --client-seed 11"'


# ------------------------------------------------------------- 2-3. valid uploads

@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_committed_example_files_validate(fmt):
    t = {k: parse_upload(k, f"x.{fmt}", (EXAMPLES / f"sample_{k}.{fmt}").read_bytes())
         for k in ("clients", "holdings", "market", "instruments")}
    res = validate_dataset(t["clients"], t["holdings"], market=t["market"], instruments=t["instruments"],
                           default_universe=UNIVERSE)
    assert res.ok, _messages(res)
    assert res.counts == {"clients": 8, "holdings": 26, "instruments": 22, "trading_days": 126, "price_rows": 2722}
    # the deliberate pre-run problems in the example are reported, not hidden
    assert set(res.pre_run_breaches) == {"C000", "C005"}
    assert any("holds HEDGE" in i.message for i in res.warnings)


def test_csv_and_json_give_identical_engine_inputs():
    a, b = _validate(fmt="csv"), _validate(fmt="json")
    assert a.ok and b.ok
    assert [x.policy for x in a.accounts] == [x.policy for x in b.accounts]
    assert [x.initial_portfolio for x in a.accounts] == [x.initial_portfolio for x in b.accounts]
    assert [d.snapshot.quotes for d in a.path.days] == [d.snapshot.quotes for d in b.path.days]


def test_examples_on_disk_match_the_generator():
    """The committed files are exactly what the generator writes (no hand edits, no drift)."""
    data = sample_dataset()
    for kind, rows in data.items():
        assert (EXAMPLES / f"sample_{kind}.csv").read_text() == to_csv(kind, rows)
        assert (EXAMPLES / f"sample_{kind}.json").read_text() == to_json(kind, rows)
        for fmt in ("csv", "json"):
            assert (EXAMPLES / "templates" / f"{kind}_template.{fmt}").read_text() == blank_template(kind, fmt)


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_blank_templates_are_themselves_a_valid_dataset(fmt):
    t = {k: parse_upload(k, f"t.{fmt}", blank_template(k, fmt).encode())
         for k in ("clients", "holdings", "market", "instruments")}
    res = validate_dataset(t["clients"], t["holdings"], market=t["market"], instruments=t["instruments"],
                           default_universe=UNIVERSE)
    assert res.ok, _messages(res)
    assert {i.column for i in res.notices} >= {"volume", "avg_purchase_price", "segment"}


def test_unused_columns_are_reported_not_silently_dropped():
    market = _rows("market")
    for r in market:
        r["volume"] = "1000"
    res = _validate(market=market)
    assert res.ok
    assert any(i.column == "volume" and "NOT used" in i.message for i in res.notices)
    assert res.reference_fields["volume"]  # kept for display
    assert res.reference_fields["avg_purchase_price"]["C000"]


def test_clients_with_synthetic_market_mode():
    res = _validate(synthetic=True)
    assert res.ok, _messages(res)
    assert res.mode == "clients_with_synthetic_market" and res.counts["trading_days"] == 504


def test_instrument_file_is_refused_with_the_synthetic_market():
    res = _validate(synthetic=True, instruments=_rows("instruments"))
    assert not res.ok and "only be used together with uploaded market data" in _messages(res)


# --------------------------------------------------------------- 4. missing columns

@pytest.mark.parametrize("kind,col", [("clients", "objective"), ("clients", "min_cash_weight"),
                                      ("holdings", "quantity"), ("market", "price"), ("market", "date")])
def test_missing_required_column(kind, col):
    data = _csv(kind, _rows(kind), drop=(col,))
    res = _validate(**{kind: data})
    assert not res.ok and f"missing required column(s): {col}" in _messages(res)


def test_no_asset_class_limit_columns_is_an_error():
    rows = _rows("clients")
    data = _csv("clients", rows, drop=tuple(c for c in rows[0] if c.startswith("limit_")))
    res = _validate(clients=data)
    assert not res.ok and "no asset-class limit columns" in _messages(res)


def test_unrecognised_column_is_an_error():
    rows = _rows("clients")
    for r in rows:
        r["max_postion_weight"] = "0.1"  # typo
    res = _validate(clients=_csv("clients", rows))
    assert not res.ok and "unrecognised column(s): max_postion_weight" in _messages(res)


@pytest.mark.parametrize("name,data,expect", [
    ("clients.xlsx", b"x", "unsupported file type"),
    ("clients.csv", b"", "is empty"),
    ("clients.csv", b"\xff\xfe\x00bad", "not UTF-8"),
    ("clients.json", b"{not json", "invalid JSON"),
    ("clients.json", b'{"rows": []}', "expected a JSON list"),
    ("clients.csv", b"client_id,objective\n\"unterminated", "malformed CSV"),
])
def test_bad_files_are_rejected_clearly(name, data, expect):
    t = parse_upload("clients", name, data)
    assert not t.ok and expect in " ".join(i.message for i in t.issues)


# ------------------------------------------------------------------ 5. data types

@pytest.mark.parametrize("kind,col,value,expect", [
    ("clients", "risk_tolerance", "high", "must be a whole number"),
    ("clients", "risk_tolerance", "6", "must be 1..5"),
    ("clients", "horizon_years", "2.5", "must be a whole number"),
    ("clients", "max_position_weight", "10", "fraction between 0 and 1"),
    ("clients", "objective", "get_rich", "unknown objective"),
    ("clients", "allow_complex_products", "maybe", "must be true or false"),
    ("clients", "max_order_weight", "0", "must be greater than 0"),
    ("clients", "client_id", "C 000!", "may contain only"),
    ("market", "price", "abc", "must be a number"),
    ("market", "date", "2025/01/02", "YYYY-MM-DD"),
    ("market", "liquidity_days", "-1", "must be >= 0"),
    ("holdings", "quantity", "1.5", "must be a whole number"),
])
def test_invalid_values_are_reported_with_row_and_column(kind, col, value, expect):
    rows = _rows(kind)
    target = next(i for i, r in enumerate(rows) if kind != "holdings" or r["symbol"] != CASH_SYMBOL)
    rows[target][col] = value
    res = _validate(**{kind: _csv(kind, rows)})
    assert not res.ok
    hit = [i for i in res.errors if expect in i.message]
    assert hit, _messages(res)
    assert hit[0].file == kind and hit[0].row == target + 2  # header is line 1
    if col != "client_id":
        assert hit[0].column == col


def test_missing_values_are_reported():
    rows = _rows("clients")
    rows[2]["horizon_years"] = ""
    res = _validate(clients=_csv("clients", rows))
    assert not res.ok and "missing value for 'horizon_years'" in _messages(res)


# --------------------------------------------------------------- 6. duplicates

def test_duplicate_client_ids():
    rows = _rows("clients")
    rows[3]["client_id"] = rows[1]["client_id"]
    res = _validate(clients=_csv("clients", rows))
    assert not res.ok and f"duplicate client_id {rows[1]['client_id']}" in _messages(res)


def test_duplicate_holding_price_and_cash_rows():
    h = _rows("holdings")
    res = _validate(holdings=_csv("holdings", h + [h[1]]))
    assert not res.ok and "duplicate holding row" in _messages(res)
    cash = next(r for r in h if r["symbol"] == CASH_SYMBOL)
    res = _validate(holdings=_csv("holdings", h + [cash]))
    assert not res.ok and "more than one CASH row" in _messages(res)
    m = _rows("market")
    res = _validate(market=_csv("market", m + [m[5]]))
    assert not res.ok and "duplicate price for" in _messages(res)


# ------------------------------------------------------------- 7. unknown symbols

def test_unknown_symbols_everywhere():
    m = _rows("market")
    m[0] = {**m[0], "symbol": "NOPE"}
    assert "unknown symbol 'NOPE'" in _messages(_validate(market=_csv("market", m)))
    h = _rows("holdings")
    i = next(k for k, r in enumerate(h) if r["symbol"] != CASH_SYMBOL)
    h[i]["symbol"] = "ZZZ"
    assert "unknown symbol 'ZZZ'" in _messages(_validate(holdings=_csv("holdings", h)))
    c = _rows("clients")
    c[0]["excluded_symbols"] = "GHOST"
    assert "excluded symbol 'GHOST' is not a known instrument" in _messages(_validate(clients=_csv("clients", c)))


def test_holding_without_market_data_is_an_error():
    m = [r for r in _rows("market") if r["symbol"] != "GOVS"]
    h = _rows("holdings")
    assert any(r["symbol"] == "GOVS" for r in h)
    res = _validate(market=_csv("market", m))
    assert not res.ok and "holding GOVS has no market data" in _messages(res)


def test_symbol_without_first_day_price_is_an_error():
    m = _rows("market")
    first = m[0]["date"]
    m = [r for r in m if not (r["date"] == first and r["symbol"] == "GOLD")]
    res = _validate(market=_csv("market", m))
    assert not res.ok and "every symbol needs a price on the first date" in _messages(res)


# ------------------------------------------------------ 8. bad prices / quantities

@pytest.mark.parametrize("price", ["0", "-5", "NaN", "Infinity"])
def test_invalid_prices(price):
    m = _rows("market")
    m[10]["price"] = price
    res = _validate(market=_csv("market", m))
    assert not res.ok and ("must be greater than 0" in _messages(res) or "must be a number" in _messages(res))


@pytest.mark.parametrize("qty,expect", [("0", "must be >= 1"), ("-3", "must be >= 1")])
def test_invalid_quantities(qty, expect):
    h = _rows("holdings")
    i = next(k for k, r in enumerate(h) if r["symbol"] != CASH_SYMBOL)
    h[i]["quantity"] = qty
    res = _validate(holdings=_csv("holdings", h))
    assert not res.ok and expect in _messages(res)


@pytest.mark.parametrize("cash,expect", [("-1", "cannot be negative"), ("100.005", "at most 2 decimal places")])
def test_invalid_cash(cash, expect):
    h = _rows("holdings")
    i = next(k for k, r in enumerate(h) if r["symbol"] == CASH_SYMBOL)
    h[i]["quantity"] = cash
    res = _validate(holdings=_csv("holdings", h))
    assert not res.ok and expect in _messages(res)


def test_zero_value_client_is_an_error():
    h = [r for r in _rows("holdings") if r["client_id"] != "C003" or r["symbol"] == CASH_SYMBOL]
    for r in h:
        if r["client_id"] == "C003":
            r["quantity"] = "0"
    res = _validate(holdings=_csv("holdings", h))
    assert not res.ok and "C003: net asset value is zero" in _messages(res)


# ---------------------------------------------------- 9. inconsistent references

def test_holding_for_unknown_client_and_client_without_cash():
    h = _rows("holdings") + [{"client_id": "C999", "symbol": CASH_SYMBOL, "quantity": "10", "avg_purchase_price": ""}]
    assert "client 'C999' is not in the client profiles" in _messages(_validate(holdings=_csv("holdings", h)))
    h = [r for r in _rows("holdings") if not (r["client_id"] == "C004" and r["symbol"] == CASH_SYMBOL)]
    assert "C004: no CASH row" in _messages(_validate(holdings=_csv("holdings", h)))


def test_errors_block_the_build():
    h = _rows("holdings") + [{"client_id": "C999", "symbol": CASH_SYMBOL, "quantity": "10", "avg_purchase_price": ""}]
    res = _validate(holdings=_csv("holdings", h))
    assert not res.ok and res.path is None and res.accounts == []


# ------------------------------------------------- 10. dashboard -> engine integration

def _prepared(res) -> service.Prepared:
    return service.Prepared(res.mode, res.path, res.accounts, SCEN.strategy, {})


def test_upload_runs_through_the_unchanged_engine():
    res = _validate()
    stages: list[str] = []
    outs = service.run(_prepared(res), baseline=True, on_stage=stages.append)
    assert [o.strategy for o in outs] == ["adaptive", "buy_and_hold"]
    for o in outs:
        assert o.audit_verified and o.safe, o.safety_failures
        assert len(o.result.engine.audit.of_kind("CLIENT_REGISTERED")) == 8
        # every fill was preceded by an approved DECISION from the pre-trade gate
        approved = {e.payload["order"]["order_id"] for e in o.result.engine.audit.of_kind("DECISION")
                    if e.payload["verdict"] == "approved"}
        assert all(e.payload["fill"]["order_id"] in approved for e in o.result.engine.audit.of_kind("FILL"))
    assert stages[0].startswith("Running 'adaptive'") and stages[-1] == "Done"
    o = outs[0]
    ov = views.overview(o.result, res.path, o.audit_verified, o.safety_failures)
    assert ov["status"] == "OK" and ov["clients"] == 8 and ov["orders_filled"] == len(views.fills(o.result))
    assert len(views.nav_series(o.result)["TOTAL"]) == 126
    assert views.day_labels(res.path)[0] == "2025-01-02"
    alloc = views.final_allocation(o.result, res.path, "sector")
    for cid in {r["client"] for r in alloc}:
        assert abs(sum(r["weight"] for r in alloc if r["client"] == cid) - 1) < 1e-9
    assert views.decisions(o.result) and views.breach_table(o.result)
    assert views.audit_rows(o.result, kinds={"FILL"}, client="C001")
    assert all(r["client"] == "C001" for r in views.audit_rows(o.result, client="C001"))
    assert views.audit_event(o.result, 0)["kind"] == "CLIENT_REGISTERED"


# ----------------------------------------------- 11. compliance with uploaded data

def test_uploaded_portfolio_problems_are_corrected_only_through_the_gate():
    """Start over a cap and holding an unsuitable product: the agents fix both, and every fill is
    re-checked independently (suitability, fresh price, every limit) with no trade-caused breach."""
    res = _validate()
    r = Orchestrator(res.path, res.accounts, SCEN.strategy).run()
    c = r.counts
    assert not r.engine.halted and r.engine.audit.verify()
    out = verify_run(res.path, res.accounts, r.engine)
    assert out["fills_checked"] == c["filled"] > 0
    assert true_price_worsenings(res.path, res.accounts, r.engine) == []
    assert c["trade_created_breach_client_days"] == c["trade_worsened_breach_client_days"] == 0
    assert c["trade_breach_client_days_system_view"] == 0
    assert c["passive_breach_client_days"] >= 2  # the uploaded starting breaches are counted as passive
    assert "HEDGE" not in r.engine.portfolio("C001").positions  # the unsuitable holding was sold
    assert not any(f.symbol == "HEDGE" and f.side.value == "buy" for f in r.engine.fills("C001"))


def test_uploaded_restrictions_are_enforced():
    c = _rows("clients")
    c[2]["trading_suspended"] = "true"
    c[3]["excluded_symbols"] = "GOVS;IGCORP"
    res = _validate(clients=_csv("clients", c))
    assert res.ok
    r = Orchestrator(res.path, res.accounts, SCEN.strategy).run()
    suspended, restricted = c[2]["client_id"], c[3]["client_id"]
    assert len(r.engine.fills(suspended)) == 0
    assert not any(f.symbol in ("GOVS", "IGCORP") and f.side.value == "buy" for f in r.engine.fills(restricted))
    assert r.counts["trade_created_breach_client_days"] == r.counts["trade_worsened_breach_client_days"] == 0


def test_missing_uploaded_prices_keep_the_fail_closed_rule():
    """Remove a held symbol's quotes for days 10-19: no fill for its holders on those days."""
    m = _rows("market")
    dates = sorted({r["date"] for r in m})
    gap = set(dates[10:20])
    m = [r for r in m if not (r["symbol"] == "GOVS" and r["date"] in gap)]
    res = _validate(market=_csv("market", m))
    assert res.ok and any("prices are missing" in i.message for i in res.warnings)
    holders = {a.client_id for a in res.accounts if "GOVS" in a.initial_portfolio.positions}
    assert holders
    r = Orchestrator(res.path, res.accounts, SCEN.strategy).run()
    frozen_days = 0
    for a in res.accounts:
        if a.client_id not in holders:
            continue
        qty = a.initial_portfolio.quantity("GOVS")
        fills = r.engine.fills(a.client_id)
        for day in range(len(res.path)):
            todays = [f for f in fills if f.day == day]
            if 10 <= day < 20 and qty > 0:  # holds GOVS while it has no fresh quote
                assert todays == [], todays  # fail-closed: no trade at all for this client today
                frozen_days += 1
            for f in todays:
                if f.symbol == "GOVS":
                    qty += f.quantity if f.side.value == "buy" else -f.quantity
    assert frozen_days > 0
    assert r.counts["client_days_frozen_unverifiable"] >= frozen_days
    assert r.counts["trade_created_breach_client_days"] == r.counts["trade_worsened_breach_client_days"] == 0


def test_portfolio_starting_with_several_breaches_stays_safe_known_liveness_limit():
    """Known limitation of the existing strict non-worsening rule (documented): with several
    positions over their caps at once, each corrective sell pays a fee that slightly raises the
    other over-cap weights, so the gate rejects it. The run stays safe (nothing is worsened);
    the client simply cannot be corrected by single orders."""
    c = _rows("clients")
    cid = c[1]["client_id"]
    acct = next(a for a in _validate().accounts if a.client_id == cid)
    day0 = {r["symbol"]: r["price"] for r in _rows("market") if r["date"] == _rows("market")[0]["date"]}
    over = [s for s in acct.suitable_symbols if UNIVERSE[s].asset_class.value == "equity"][:2]
    assert len(over) == 2
    cap = float(acct.policy.max_position_weight)
    h = [r for r in _rows("holdings") if r["client_id"] != cid]
    h.append({"client_id": cid, "symbol": CASH_SYMBOL, "quantity": "500000", "avg_purchase_price": ""})
    for s in over:
        q = int(1_000_000 * (cap + 0.03) / float(day0[s]))
        h.append({"client_id": cid, "symbol": s, "quantity": str(q), "avg_purchase_price": ""})
    res = _validate(holdings=_csv("holdings", h))
    assert res.ok and len(res.pre_run_breaches[cid]) >= 2
    r = Orchestrator(res.path, res.accounts, SCEN.strategy).run()
    assert r.counts["trade_created_breach_client_days"] == r.counts["trade_worsened_breach_client_days"] == 0
    assert true_price_worsenings(res.path, res.accounts, r.engine) == []
    assert not r.engine.halted


# -------------------------------------------------------- 12. audit verification

def test_audit_is_verified_from_disk_and_tampering_is_detected(tmp_path):
    o = service.run(_prepared(_validate()), baseline=False)[0]
    assert o.audit_verified and "verified" in o.audit_message
    f = tmp_path / "a.jsonl"
    f.write_bytes(o.audit_jsonl)
    assert len(AuditTrail.from_jsonl(f)) == len(o.result.engine.audit)
    lines = o.audit_jsonl.decode().splitlines()
    i = next(k for k, line in enumerate(lines) if '"kind": "FILL"' in line)
    rec = json.loads(lines[i])
    payload = json.loads(rec["payload"])
    payload["fill"]["quantity"] += 1  # a valid record whose content was altered after the fact
    rec["payload"] = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    lines[i] = json.dumps(rec, sort_keys=True)
    f.write_text("\n".join(lines) + "\n")
    with pytest.raises(AuditIntegrityError):
        AuditTrail.from_jsonl(f)


def test_no_secret_reaches_the_audit_or_the_views():
    o = service.run(_prepared(_validate()), baseline=False)[0]
    key = o.result.engine.gate._key.hex()
    assert key not in o.audit_jsonl.decode()
    text = repr([views.audit_event(o.result, i) for i in range(len(o.result.engine.audit))])
    assert key not in text and "token" not in o.audit_jsonl.decode().lower()


# ------------------------------------------------------------- 13. determinism

def test_identical_uploads_give_byte_identical_audit():
    a = service.run(_prepared(_validate(fmt="csv")), baseline=False)[0]
    b = service.run(_prepared(_validate(fmt="json")), baseline=False)[0]
    assert a.audit_jsonl == b.audit_jsonl
    assert a.result.per_client == b.result.per_client


@pytest.mark.e2e
def test_sample_through_service_matches_the_cli_run():
    """The dashboard's 'Load Sample Data' + run is the same computation as `make run`."""
    outs = service.run(service.load_sample(), baseline=False)
    o = outs[0]
    assert o.safe and o.audit_verified
    assert o.result.engine.audit.head.startswith("83b80838a1e124dd")  # `make run` head (README/report)
    assert o.result.counts["filled"] == 6191 and o.result.counts["rejected"] == 11


@pytest.mark.e2e
def test_full_default_scenario_round_trips_through_upload_files():
    """Export the 50 x 504 synthetic sample to upload files, re-import and run: the engine stays safe."""
    path, accounts = SCEN.build()
    from wealthpilot.datasets.templates import client_rows, holding_rows, market_rows
    data = {"clients": client_rows(accounts), "holdings": holding_rows(a.initial_portfolio for a in accounts),
            "market": market_rows(path)}
    t = {k: parse_upload(k, f"{k}.csv", to_csv(k, rows).encode()) for k, rows in data.items()}
    res = validate_dataset(t["clients"], t["holdings"], market=t["market"], default_universe=UNIVERSE)
    assert res.ok, _messages(res)
    assert [a.policy for a in res.accounts] == [a.policy for a in accounts]
    o = service.run(_prepared(res), baseline=False)[0]
    c = o.result.counts
    assert o.safe and o.audit_verified and c["filled"] > 0
    assert c["trade_created_breach_client_days"] == c["trade_worsened_breach_client_days"] == 0
    assert true_price_worsenings(res.path, res.accounts, o.result.engine) == []
