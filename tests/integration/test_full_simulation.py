"""Phase 3 end-to-end: 50 clients x 504 days, autonomous agents, through the unchanged gate.

Checks: the engine never halts, the audit chain verifies (also after a round-trip to disk),
an independent oracle replays and re-verifies every single fill, results are reproducible,
and the system keeps limits far better than a buy-and-hold baseline under the same gate.
Numbers printed here are real measurements from this run.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from wealthpilot.audit import AuditTrail
from wealthpilot.run import main as run_main
from wealthpilot.simulation import Orchestrator

from sim_helpers import scenario_data
from sim_oracle import verify_run


@pytest.fixture(scope="module")
def adaptive():
    s, path, accounts = scenario_data()
    return path, accounts, Orchestrator(path, accounts, s.strategy).run()


@pytest.fixture(scope="module")
def baseline():
    s, path, accounts = scenario_data()
    return Orchestrator(path, accounts, dataclasses.replace(s.strategy, strategy="buy_and_hold")).run()


def test_full_horizon_runs_clean(adaptive):
    path, accounts, r = adaptive
    c = r.counts
    assert len(path) == 504 and len(accounts) == 50
    assert c["engine_halted"] == 0 and not r.engine.halted
    assert r.engine.audit.verify()
    assert c.get("client_days_unvaluable", 0) == 0
    assert c.get("client_days_trades_worsened_true_price_breach", 0) == 0
    assert c["filled"] > 1000
    assert r.runtime_seconds < 120
    print(f"\nadaptive: {r.runtime_seconds:.1f}s fills={c['filled']} rejected={c['rejected']} "
          f"breach_client_days={c.get('monitor_client_days_with_breach', 0)} top={c['top_rejection_reasons']}")


def test_every_fill_independently_reverified(adaptive):
    path, accounts, r = adaptive
    out = verify_run(path, accounts, r.engine)
    assert out["fills_checked"] == r.counts["filled"] and out["buys_checked"] > 0


def test_breaches_are_rare_and_never_caused_by_trades(adaptive):
    path, accounts, r = adaptive
    breach_days = r.counts.get("monitor_client_days_with_breach", 0)
    # Market moves can push a weight over a cap overnight (a passive breach); the system must cure
    # them quickly. Allow at most 1% of client-days to start the day in a passive breach.
    assert breach_days <= 0.01 * 50 * 504
    # Fill-level proof that no trade created or worsened a breach is the oracle test above.


def test_adaptive_keeps_limits_far_better_than_buy_and_hold(adaptive, baseline):
    _, _, r = adaptive
    assert baseline.counts["engine_halted"] == 0
    a_breach = r.counts.get("monitor_client_days_with_breach", 0)
    b_breach = baseline.counts.get("baseline_client_days_with_breach", 0)
    print(f"\nbreach client-days adaptive={a_breach} buy_and_hold={b_breach}")
    assert a_breach * 10 < b_breach
    a, b = r.summary["all_clients"], baseline.summary["all_clients"]
    print("median  adaptive vs buy_and_hold: " + ", ".join(
        f"{k}={a[k]['median']:.4f}/{b[k]['median']:.4f}" for k in ("ann_return", "ann_vol", "max_drawdown", "sharpe")))
    # risk control: realised vol stays within the clients' budgets on average
    assert a["vol_to_budget"]["median"] <= 1.0


def test_targets_reflect_client_profile(adaptive):
    """Lower-risk archetypes run at lower realised volatility than higher-risk ones."""
    _, accounts, r = adaptive
    by_risk: dict[int, list[float]] = {}
    for a in accounts:
        by_risk.setdefault(int(a.policy.risk_tolerance), []).append(r.per_client[a.client_id]["ann_vol"])
    med = {k: sorted(v)[len(v) // 2] for k, v in by_risk.items()}
    lo, hi = min(med), max(med)
    assert med[lo] < med[hi], med


def test_deterministic_replay():
    s, path, accounts = scenario_data()
    heads = [Orchestrator(path, accounts, s.strategy, days=80).run().engine.audit.head for _ in range(2)]
    assert heads[0] == heads[1]


def test_cli_writes_verified_report(tmp_path, capsys):
    rc = run_main(["--out", str(tmp_path), "--no-baseline"])
    assert rc == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["clients"] == 50 and report["days"] == 504
    run = report["runs"][0]
    assert run["strategy"] == "adaptive" and run["counts"]["engine_halted"] == 0
    assert len(run["per_client"]) == 50
    AuditTrail.from_jsonl(tmp_path / "audit_adaptive.jsonl")  # raises if tampered
    assert "verified" in capsys.readouterr().out
