"""End-to-end tests of the complete application, exactly as an evaluator runs it.

* the CLI behind ``make run`` as a subprocess: full 50 x 504 run, outputs, audit re-verification,
  the three-minute budget;
* reproducibility: identical seeds -> byte-identical audit files; different seeds -> different runs;
* hostile / malformed inputs -> exit code 2 with a clear message, never a traceback;
* a deliberately BROKEN engine (gate approves everything, post-trade checker disabled) must make
  the application fail loudly with exit code 1 - the last line of defence is the true-price
  breach accounting, independent of both safety layers;
* Docker (opt-in: needs a Docker daemon and network access to PyPI for the build).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wealthpilot import run as app
from wealthpilot.audit import AuditTrail
from wealthpilot.compliance import PreTradeGate
from wealthpilot.compliance.invariants import PostTradeInvariantChecker
from wealthpilot.compliance.results import Decision, RuleResult, Verdict
from wealthpilot.agents import PortfolioManagerAgent
from wealthpilot.domain import AssetClass, Order, Side
from wealthpilot.portfolio.rebalance import Plan

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
BUDGET_SECONDS = 180  # challenge mandate


def cli(*args: str, timeout: int = BUDGET_SECONDS) -> tuple[subprocess.CompletedProcess, float]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    t0 = time.perf_counter()
    p = subprocess.run([sys.executable, "-m", "wealthpilot.run", *args], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=timeout)
    return p, time.perf_counter() - t0


def short_scenario(tmp: Path, days: int = 40, **market_overrides) -> Path:
    """A copy of the default scenario with a shorter horizon (for the slow negative tests)."""
    for name in ("clients.default.json", "strategy.default.json"):
        shutil.copy(CONFIG / name, tmp / name)
    market = json.loads((CONFIG / "market.default.json").read_text())
    market["trading_days"] = days
    market.update(market_overrides)
    (tmp / "market.json").write_text(json.dumps(market))
    scen = json.loads((CONFIG / "scenario.default.json").read_text())
    scen["market_config"] = "market.json"
    (tmp / "scenario.json").write_text(json.dumps(scen))
    return tmp / "scenario.json"


def _strip_runtime(report: dict) -> dict:
    report = json.loads(json.dumps(report))
    report.pop("total_runtime_seconds")
    for r in report["runs"]:
        r.pop("runtime_seconds")
    return report


# ------------------------------------------------------------------ the real application


@pytest.mark.e2e
def test_make_run_command_end_to_end_within_budget(tmp_path):
    p, seconds = cli("--out", str(tmp_path))
    assert p.returncode == 0, p.stderr
    assert seconds < BUDGET_SECONDS
    assert "RESULT: OK" in p.stdout and p.stderr == ""
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["status"] == "ok" and report["clients"] == 50 and report["days"] == 504
    assert report["stale_holdings_policy"] == "fail_closed"
    assert [r["strategy"] for r in report["runs"]] == ["adaptive", "buy_and_hold"]
    for r in report["runs"]:
        c = r["counts"]
        assert r["safety_failures"] == [] and c["engine_halted"] == 0
        assert c["trade_created_breach_client_days"] == c["trade_worsened_breach_client_days"] == 0
        assert c["trade_breach_client_days_system_view"] == 0 and r["trade_breach_events"] == []
        assert c["client_days"] == 50 * 504 and len(r["per_client"]) == 50
        trail = AuditTrail.from_jsonl(tmp_path / r["audit"]["file"])  # independent re-verification
        assert trail.head == r["audit"]["head_sha256"] and len(trail) == r["audit"]["events"]
    print(f"\nmake-run equivalent: {seconds:.1f}s wall-clock, adaptive fills="
          f"{report['runs'][0]['counts']['filled']}")


@pytest.mark.e2e
def test_identical_seeds_give_byte_identical_audit_and_report(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for out in (a, b):
        p, _ = cli("--out", str(out), "--no-baseline")
        assert p.returncode == 0, p.stderr
    assert (a / "audit_adaptive.jsonl").read_bytes() == (b / "audit_adaptive.jsonl").read_bytes()
    ra, rb = (json.loads((d / "report.json").read_text()) for d in (a, b))
    assert _strip_runtime(ra) == _strip_runtime(rb)


@pytest.mark.e2e
def test_different_seeds_differ_and_stay_safe(tmp_path):
    p, _ = cli("--out", str(tmp_path), "--no-baseline", "--market-seed", "7", "--client-seed", "11")
    assert p.returncode == 0, p.stderr
    report = json.loads((tmp_path / "report.json").read_text())
    assert (report["market_seed"], report["client_seed"]) == (7, 11)
    default_head = "83b80838a1e124dd"  # head of the default-seed adaptive trail (see the test above / README)
    assert not report["runs"][0]["audit"]["head_sha256"].startswith(default_head)
    assert report["runs"][0]["counts"]["trade_created_breach_client_days"] == 0


# -------------------------------------------------------------------- hostile inputs


@pytest.mark.parametrize("make_input, expect", [
    (lambda d: d / "does_not_exist.json", "No such file"),
    (lambda d: (d / "bad.json").write_text("{not json") and d / "bad.json", "JSONDecodeError"),
    (lambda d: (d / "s.json").write_text(json.dumps({"market_seed": 1})) and d / "s.json", "missing scenario key"),
    (lambda d: _with_market(d, crash_prob_per_day=-1), "crash"),
    (lambda d: _with_market(d, trading_days=0), "trading_days"),
    (lambda d: _with_strategy(d, limit_buffer=7), "limit_buffer"),
])
def test_malformed_inputs_exit_2_with_clear_message(tmp_path, capsys, make_input, expect):
    rc = app.main(["--scenario", str(make_input(tmp_path)), "--out", str(tmp_path / "out")])
    err = capsys.readouterr().err
    assert rc == 2 and "INPUT ERROR" in err and expect in err, err
    assert not (tmp_path / "out" / "report.json").exists()


def _with_market(d: Path, **kw) -> Path:
    scen = short_scenario(d, days=10)
    m = json.loads((d / "market.json").read_text())
    for k, v in kw.items():
        if k in m.get("events", {}):
            m["events"][k] = v
        else:
            m[k] = v
    (d / "market.json").write_text(json.dumps(m))
    return scen


def _with_strategy(d: Path, **kw) -> Path:
    scen = short_scenario(d, days=10)
    s = json.loads((d / "strategy.default.json").read_text())
    s.update(kw)
    (d / "strategy.default.json").write_text(json.dumps(s))
    return scen


def test_unknown_cli_option_value_is_rejected():
    p, _ = cli("--stale-policy", "yolo", timeout=60)
    assert p.returncode == 2 and "invalid choice" in p.stderr


# ------------------------------------------------- a broken engine must fail loudly


class ApproveEverythingGate(PreTradeGate):
    """Simulated defect: a gate that approves anything with a valid-looking token."""

    def evaluate(self, o, policy, portfolio, snap):
        from wealthpilot.compliance.gate import order_fingerprint, state_fingerprint
        from wealthpilot.compliance.projection import project
        from wealthpilot.compliance.results import ApprovalToken
        proj = project(o, portfolio, snap.quotes[o.symbol].price, self.config.fee_bps)
        ofp, sfp = order_fingerprint(o), state_fingerprint(portfolio, policy, snap)
        return Decision(o, Verdict.APPROVED, (RuleResult("STAMP", True, "ok"),), proj,
                        ApprovalToken(ofp, sfp, self._sign(ofp, sfp)))


class ConcentratingManager(PortfolioManagerAgent):
    """Simulated defect: on day 5 buys one equity worth ~40% of NAV (far above every position cap)."""

    def decide(self, day, portfolio, exp, policy, view, universe, risk, scale, flags):
        if day != 5:
            return super().decide(day, portfolio, exp, policy, view, universe, risk, scale, flags)
        sym = next(s for s in sorted(universe) if universe[s].asset_class is AssetClass.EQUITY
                   and s in view.quotes and view.quotes[s].as_of_day == day)
        qty = int(exp.nav * 4 / 10 / view.quotes[sym].price)
        return Plan((Order(f"{self.client_id}-bad{day}", self.client_id, sym, Side.BUY, qty),), (), {})


def _break(monkeypatch, disable_checker: bool):
    import wealthpilot.simulation.orchestrator as orch
    monkeypatch.setattr(orch, "PreTradeGate", ApproveEverythingGate)
    monkeypatch.setattr(orch, "PortfolioManagerAgent", ConcentratingManager)
    if disable_checker:
        monkeypatch.setattr(PostTradeInvariantChecker, "check", lambda *a, **k: None)


def test_halt_by_post_trade_checker_gives_exit_1(tmp_path, monkeypatch, capsys):
    _break(monkeypatch, disable_checker=False)
    rc = app.main(["--scenario", str(short_scenario(tmp_path)), "--out", str(tmp_path / "out"), "--no-baseline"])
    err = capsys.readouterr().err
    assert rc == 1 and "SAFETY FAILURE" in err and "engine halted" in err, err
    assert "I6 breach created/worsened" in err, err  # the actual violation is quoted, not just "True"
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert report["status"] == "safety_failure"


def test_trade_caused_breach_detected_even_if_gate_and_checker_are_both_broken(tmp_path, monkeypatch, capsys):
    _break(monkeypatch, disable_checker=True)
    rc = app.main(["--scenario", str(short_scenario(tmp_path)), "--out", str(tmp_path / "out"), "--no-baseline"])
    err = capsys.readouterr().err
    assert rc == 1 and "SAFETY FAILURE" in err and "CREATED a compliance breach" in err, err
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    run = report["runs"][0]
    assert report["status"] == "safety_failure" and run["counts"]["trade_created_breach_client_days"] > 0
    assert any(e["day"] == 5 and e["created"] for e in run["trade_breach_events"])


# ---------------------------------------------------------------------------- Docker


def _docker_ok() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


@pytest.mark.e2e
@pytest.mark.skipif(os.environ.get("WEALTHPILOT_TEST_DOCKER") != "1" or not _docker_ok(),
                    reason="opt-in: set WEALTHPILOT_TEST_DOCKER=1 with a running Docker daemon (make test-docker)")
def test_docker_image_runs_full_simulation_identically(tmp_path):
    image = os.environ.get("WEALTHPILOT_DOCKER_IMAGE")
    if not image:  # build the committed Dockerfile (needs network access to PyPI)
        image = "wealthpilot:e2e"
        b = subprocess.run(["docker", "build", "-t", image, str(ROOT)], capture_output=True, text=True, timeout=600)
        assert b.returncode == 0, b.stderr[-2000:]
    out = tmp_path / "docker_out"
    out.mkdir()
    t0 = time.perf_counter()
    p = subprocess.run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                        "-v", f"{out}:/app/out", image], capture_output=True, text=True, timeout=BUDGET_SECONDS)
    seconds = time.perf_counter() - t0
    assert p.returncode == 0, p.stderr
    assert seconds < BUDGET_SECONDS
    report = json.loads((out / "report.json").read_text())
    assert report["status"] == "ok"
    for r in report["runs"]:
        assert AuditTrail.from_jsonl(out / r["audit"]["file"]).head == r["audit"]["head_sha256"]
    local = tmp_path / "local"
    lp, _ = cli("--out", str(local))
    assert lp.returncode == 0
    for name in ("audit_adaptive.jsonl", "audit_buy_and_hold.jsonl"):  # same bytes as the local interpreter
        assert (out / name).read_bytes() == (local / name).read_bytes()
    print(f"\ndocker run: {seconds:.1f}s, python {report['environment']['python']}")


def test_unwritable_output_location_exits_2_with_hint(tmp_path, capsys):
    blocker = tmp_path / "out_is_a_file"
    blocker.write_text("x")
    rc = app.main(["--scenario", str(short_scenario(tmp_path, days=5)), "--out", str(blocker), "--no-baseline"])
    err = capsys.readouterr().err
    assert rc == 2 and "not writable" in err and "--user" in err, err
