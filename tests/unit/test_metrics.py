"""Performance metrics on hand-checkable NAV series."""

import math

import pytest

from wealthpilot.simulation.metrics import ClientSeries, _annualise, client_metrics, summarise


def test_flat_nav():
    m = _annualise([100.0] * 10, 0.0)
    assert m["total_return"] == 0 and m["ann_vol"] == 0 and m["max_drawdown"] == 0 and m["sharpe"] == 0


def test_constant_growth_has_zero_vol_and_exact_return():
    nav = [100 * 1.001 ** i for i in range(253)]  # 252 daily returns = one year
    m = _annualise(nav, 0.0)
    assert m["ann_return"] == pytest.approx(1.001 ** 252 - 1)
    assert m["ann_vol"] == pytest.approx(0.0, abs=1e-12)
    assert m["max_drawdown"] == 0


def test_max_drawdown_peak_to_trough():
    m = _annualise([100, 120, 90, 110, 80, 130], 0.0)
    assert m["max_drawdown"] == pytest.approx(80 / 120 - 1)


def test_alternating_returns_vol_and_sortino():
    nav = [100.0]
    for i in range(100):
        nav.append(nav[-1] * (1.01 if i % 2 == 0 else 0.99))
    m = _annualise(nav, 0.0)
    assert m["ann_vol"] == pytest.approx(0.01 * math.sqrt(252), rel=1e-6)
    assert m["sortino"] != 0


def test_client_metrics_turnover_and_budget():
    s = ClientSeries(nav=[100.0] * 253, cash_weight=[0.1] * 253, traded_notional=200.0, fills=3)
    m = client_metrics(s, 0.03, 0.10)
    assert m["turnover"] == pytest.approx(2.0)  # 200 traded / 100 avg NAV / 1 year
    assert m["avg_cash_weight"] == pytest.approx(0.1)
    assert m["vol_to_budget"] == 0 and m["fills"] == 3


def test_summarise_groups_by_archetype():
    s = ClientSeries(nav=[100.0, 101.0], cash_weight=[0, 0])
    per = {"A": client_metrics(s, 0, 0.1), "B": client_metrics(s, 0, 0.1)}
    out = summarise(per, {"A": "x", "B": "y"})
    assert set(out["by_archetype"]) == {"x", "y"}
    assert out["aggregate_nav_end"] == pytest.approx(202.0)
    assert out["aggregate_nav_start"] == pytest.approx(200.0)
