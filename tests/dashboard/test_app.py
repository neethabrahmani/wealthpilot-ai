"""Dashboard tests with Streamlit's AppTest (headless). Skipped when the dashboard dependencies are
not installed (`make dashboard-install`), so the core `make test` needs nothing extra."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[2] / "dashboard" / "app.py")
PAGES = ["Overview", "Data Input", "Portfolio Analytics", "Compliance Monitoring", "Audit Trail"]


def _app(timeout: int = 120) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=timeout)
    at.run()
    assert not at.exception
    return at


def _button(elements, label: str):
    return next(b for b in elements if b.label == label)


def _visit_all_pages(at: AppTest) -> None:
    for page in PAGES:
        at.sidebar.radio(key="page").set_value(page).run()
        assert not at.exception, (page, at.exception)


def _use_bundled_example(at: AppTest, synthetic_market: bool = False) -> None:
    at.sidebar.radio(key="page").set_value("Data Input").run()
    if synthetic_market:
        at.radio[0].set_value("Use the synthetic market (My Clients + Synthetic Market)").run()
    _button(at.button, "Validate the bundled example dataset").click().run()
    assert any(s.value.startswith("Validation passed") for s in at.success)
    use = _button(at.button, "Use this dataset")
    assert use.disabled  # confirmation is required before execution
    next(c for c in at.checkbox if c.label.startswith("I have reviewed")).check().run()
    _button(at.button, "Use this dataset").click().run()
    assert not at.exception


def test_every_page_renders_without_data():
    at = _app()
    assert _button(at.sidebar.button, "Run Simulation").disabled
    _visit_all_pages(at)
    at.sidebar.radio(key="page").set_value("Portfolio Analytics").run()
    assert any("Run a simulation first" in i.value for i in at.info)


def test_example_upload_validate_confirm_run_and_inspect():
    at = _app()
    _use_bundled_example(at)
    assert at.session_state["prepared"].source == "uploaded"
    run = _button(at.sidebar.button, "Run Simulation")
    assert not run.disabled  # enabled right after confirmation (sidebar redrawn)
    run.click().run()
    assert not at.exception and not at.error
    outs = at.session_state["outcomes"]
    assert [o.strategy for o in outs] == ["adaptive", "buy_and_hold"]
    assert all(o.safe and o.audit_verified for o in outs)
    _visit_all_pages(at)
    at.sidebar.radio(key="page").set_value("Compliance Monitoring").run()
    m = {x.label: x.value for x in at.metric}
    assert m["Client-days a trade CREATED a breach"] == "0" and m["Client-days a trade WORSENED a breach"] == "0"
    assert m["Audit chain"] == "verified" and m["Overall"] == "OK"
    at.sidebar.radio(key="strategy_view").set_value("buy_and_hold").run()
    _visit_all_pages(at)


def test_my_clients_with_synthetic_market_mode():
    at = _app()
    _use_bundled_example(at, synthetic_market=True)
    p = at.session_state["prepared"]
    assert p.source == "clients_with_synthetic_market" and len(p.path) == 504
    at.sidebar.checkbox[0].uncheck().run()  # system only
    _button(at.sidebar.button, "Run Simulation").click().run()
    o = at.session_state["outcomes"][0]
    assert o.safe and o.audit_verified
    _visit_all_pages(at)


@pytest.mark.e2e
def test_load_sample_data_and_run_matches_the_cli():
    at = _app(timeout=300)
    _button(at.sidebar.button, "Load Sample Data").click().run()
    assert at.session_state["prepared"].reproduce["market_seed"] == 20261206
    at.sidebar.checkbox[0].uncheck().run()
    _button(at.sidebar.button, "Run Simulation").click().run()
    o = at.session_state["outcomes"][0]
    assert o.safe and o.audit_verified
    assert o.result.engine.audit.head.startswith("83b80838a1e124dd")  # same as `make run`
    assert o.result.counts["filled"] == 6191 and o.result.counts["rejected"] == 11
    _visit_all_pages(at)
