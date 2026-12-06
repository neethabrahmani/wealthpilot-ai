"""Independent oracle for Phase 3 runs.

Replays every fill of a finished simulation with its own ledger and its own last-known-price
book, and re-checks each one from scratch: suitability on that day, a fresh same-day execution
price equal to the true price, no limit made worse (at the valuation view and, for buys, in the
worst case of stale prices), no negative cash, no short. Finally the replayed ledgers must
equal the engine's portfolios exactly. It shares no state with the engine.
"""

from __future__ import annotations

from decimal import Decimal

from wealthpilot.compliance import measure_breaches
from wealthpilot.compliance.invariants import suitability_violations
from wealthpilot.domain import MarketSnapshot, Order, Portfolio, Side
from wealthpilot.domain.money import ZERO

BAND = (Decimal("0.05"), Decimal("0.50"), 0)


def verify_run(path, accounts, engine, policy_at=None, days=None, fail_closed: bool = True) -> dict:
    """``policy_at(cid, day)`` returns the policy in force (defaults to the initial policy).

    With ``fail_closed`` (the gate's default) two more checks apply to every fill:
    * every holding had a fresh quote that day (else the fill should have been refused), and
    * the fill created or worsened NO breach measured at TRUE prices, which the system never sees.
    """
    ledgers = {a.client_id: a.initial_portfolio for a in accounts}
    initial = {a.client_id: a.policy for a in accounts}
    policy_at = policy_at or (lambda cid, day: initial[cid])
    fills_by_day: dict[int, list] = {}
    for a in accounts:
        for f in engine.fills(a.client_id):
            fills_by_day.setdefault(f.day, []).append(f)
    book: dict = {}
    checked = buys = true_checked = 0
    n_days = len(path) if days is None else days
    for md in path.days[:n_days]:
        for s, q in md.snapshot.quotes.items():
            if q.as_of_day <= md.day and q.price > 0 and (s not in book or q.as_of_day >= book[s].as_of_day):
                book[s] = q
        view = MarketSnapshot(md.day, md.snapshot.quotes, dict(book))
        uni = path.instruments_on(md.day)
        # Fills of one client on one day happen in submission order; engine.fills preserves that order.
        for f in fills_by_day.get(md.day, []):
            cid = f.client_id
            policy = policy_at(cid, md.day)
            pf = ledgers[cid]
            order = Order(f.order_id, cid, f.symbol, f.side, f.quantity)
            assert suitability_violations(order, policy, uni) == [], (md.day, f)
            q = md.snapshot.quotes.get(f.symbol)
            assert q is not None and q.as_of_day == md.day and f.price == q.price == md.true_prices[f.symbol], f
            signed = f.quantity if f.side is Side.BUY else -f.quantity
            cash = pf.cash - signed * f.price - f.fee
            positions = dict(pf.positions)
            positions[f.symbol] = positions.get(f.symbol, 0) + signed
            assert positions[f.symbol] >= 0 and cash >= 0, f
            after = Portfolio(cid, cash, {s: n for s, n in positions.items() if n})
            b0 = measure_breaches(pf, policy, view, uni)
            for label, ex in measure_breaches(after, policy, view, uni).items():
                assert ex <= b0.get(label, ZERO), (md.day, cid, label, f)
            if fail_closed:
                unpriced = [s for s in pf.positions
                            if (q := md.snapshot.quotes.get(s)) is None or q.as_of_day != md.day]
                assert not unpriced, ("fill while holdings lacked a fresh price", md.day, cid, unpriced, f)
                true = MarketSnapshot(md.day, {s: _q(p, md.day) for s, p in md.true_prices.items()})
                t0 = measure_breaches(pf, policy, true, uni)
                for label, ex in measure_breaches(after, policy, true, uni).items():
                    assert ex <= t0.get(label, ZERO), ("true-price breach created/worsened", md.day, cid, label, f)
                true_checked += 1
            if f.side is Side.BUY:
                buys += 1
                w0 = measure_breaches(pf, policy, view, uni, stale_band=BAND)
                for label, ex in measure_breaches(after, policy, view, uni, stale_band=BAND).items():
                    assert ex <= w0.get(label, ZERO), (md.day, cid, "worst-case", label, f)
            ledgers[cid] = after
            checked += 1
    for cid, pf in ledgers.items():
        eng = engine.portfolio(cid)
        assert pf.cash == eng.cash and dict(pf.positions) == dict(eng.positions), cid
    return {"fills_checked": checked, "buys_checked": buys, "true_price_checked": true_checked}


def true_price_worsenings(path, accounts, engine) -> list[dict]:
    """Client-days on which the day's fills made some limit worse when measured at TRUE prices
    (which the agents and the gate never see). For each, records whether the breach was hidden:
    some holding in the breached group had no fresh quote that day."""
    from itertools import groupby

    out = []
    for a in accounts:
        cid, led = a.client_id, a.initial_portfolio
        for day, fs in groupby(engine.fills(cid), key=lambda f: f.day):
            md, uni = path.days[day], path.instruments_on(day)
            true = MarketSnapshot(day, {s: _q(p, day) for s, p in md.true_prices.items()})
            before = led
            for f in fs:
                signed = f.quantity if f.side is Side.BUY else -f.quantity
                pos = dict(led.positions)
                pos[f.symbol] = pos.get(f.symbol, 0) + signed
                led = Portfolio(cid, led.cash - signed * f.price - f.fee, {s: n for s, n in pos.items() if n})
            b0 = measure_breaches(before, a.policy, true, uni)
            for label, ex in measure_breaches(led, a.policy, true, uni).items():
                if ex > b0.get(label, ZERO):
                    members = [s for s in before.positions if _in_group(label, s, uni)]
                    hidden = any((q := md.snapshot.quotes.get(s)) is None or q.as_of_day != day for s in members)
                    out.append({"client": cid, "day": day, "label": label, "hidden": hidden,
                                "increase": ex - b0.get(label, ZERO)})
    return out


def _in_group(label: str, symbol: str, uni) -> bool:
    inst = uni[symbol]
    if label.startswith("position "):
        return label == f"position {symbol}"
    if label.startswith("sector "):
        return label == f"sector {inst.sector}"
    if label.startswith("asset class "):
        return label == f"asset class {inst.asset_class.value}"
    return True  # min cash: every holding matters


def _q(price, day):
    from wealthpilot.domain import PriceQuote
    return PriceQuote(price, day)
