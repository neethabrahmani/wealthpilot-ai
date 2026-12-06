# Phase 1: Compliance and Suitability Engine, explained

> The one promise this phase must keep: **no unsuitable or non-compliant trade can ever execute.**
> If anything is unclear, broken or surprising, the answer is "reject".

## The big picture

```
 Agent proposes Order
        │
        ▼
┌─────────────────────── ExecutionEngine.submit() ───────────────────────┐
│ 0. halted? duplicate id? wrong client? unknown client?  → REJECT       │
│ 1. PreTradeGate.evaluate()                                             │
│      Stage 1  Integrity    (well-formed? known symbol? good price?)    │
│      Stage 2  Suitability  (right product for this client?)           │
│      Stage 3  Limits       (portfolio still within limits afterwards?) │
│      → Decision  (+ signed ApprovalToken only if every rule passed)    │
│ 2. audit DECISION                                                      │
│ 3. verify token (genuine? same order? portfolio unchanged?)            │
│ 4. build new Portfolio (immutable)                                     │
│ 5. PostTradeInvariantChecker (independent second check)              │
│      violation → discard, audit, HALT everything                       │
│ 6. audit FILL → commit (one assignment)                                │
└────────────────────────────────────────────────────────────────────────┘
```

## Module by module

### `domain/`: the vocabulary
- **`money.py`**: all money is `Decimal`, never `float`. In float, `0.1 + 0.2` is `0.30000000000000004`, so a ledger would drift by tiny amounts and "cash reconciles to the cent" could never be checked exactly. Floats are refused outright.
- **`enums.py`**: risk levels 1–5 are used for both clients (*tolerance*) and products (*rating*), so the comparison is simple: a product's rating must be ≤ the client's tolerance. Each objective also has a risk ceiling. A thrill-seeking client who says their goal is *capital preservation* is capped at 2.
- **`models.py`**:
  - `ClientPolicy`: the client's investment policy (risk, objective, horizon, caps, exclusions).
  - `Instrument`: a product and the facts suitability needs (risk, sector, liquidity, complexity).
  - `Portfolio`: cash plus positions. It is **frozen**: it can't be changed, only replaced. It cannot even be *created* with negative cash or a short position.
  - `Order`: deliberately *not* validated, because orders come from agents (or attackers) and must be rejected with a reason, not crash the program.

### `compliance/`: the rule book
- **`projection.py`**: builds the "what-if" portfolio, i.e. what the portfolio would look like after the trade, and computes weights (position %, sector %, asset class %, cash %). Limits are checked on this *future* state. If any holding can't be priced, it raises an error, and an error means reject.
- **`rules.py`**: the `Rule` base class plus the **integrity** rules. Each rule is a small class with a code such as `SUIT_RISK` and a pure `evaluate()` method. Adding a rule means adding one class to a list, which is useful when examiners change a constraint live.
- **`suitability.py`**: product versus client: risk, excluded sectors and symbols, complex products, horizon, liquidity, allowed asset classes. These apply to **buys only**: selling never adds risk, and selling something that has *become* unsuitable is exactly what a good manager should do.
- **`limits.py`**: portfolio caps.
  - *Hard* limits are never broken: no short selling, no negative cash, no single order above X% of NAV ("fat-finger" guard).
  - *Band* limits (position, sector, asset class, minimum cash) use the **non-worsening rule**. Prices move by themselves, so a position bought at 9% can rally to 16% with no trade at all (a *passive* breach). The system must be allowed to *sell* that down, even if it is still above the cap after the sale. So the rule is: **a trade may never create a breach or make an existing breach bigger.**
- **`gate.py`**: runs all the rules.
  - **Fail-closed:** a rule that crashes, or returns anything other than a clear pass, counts as a failure.
  - On approval it issues an **`ApprovalToken`** signed with HMAC-SHA256, using a secret only that gate knows. The token covers the exact order *and* the exact portfolio, policy and prices. If anything changes between approval and execution, the token stops verifying.
- **`invariants.py`**: the **second pair of eyes**. Written separately from the rules, with its own valuation code, it re-checks every fill: identity, no shorts or overdraft, units conserved, cash matches to the cent, suitability, no breach created or worsened, order size. If the gate and this checker ever disagree, something is badly wrong, so the engine **halts all trading** (a kill switch).

### `execution/engine.py`: the only thing that changes a portfolio
Order ids are single-use, so the same order cannot fill twice. An agent can only trade for the client it works for (`acting_for`). The new portfolio is swapped in with one assignment as the very last step, so a trade is applied in full or not at all.

### `audit/trail.py`: the black-box recorder
An append-only list where each entry stores the hash of the previous one, forming a chain. Edit, delete or reorder any old entry and `verify()` points to where the chain broke. Timestamps are simulation days, so the same run gives the same log, byte for byte.

## How we prove it works (`tests/`)
| Test file | What it proves |
|---|---|
| `unit/test_models.py` | Bad data can't even be created (floats, NaN, shorts, negative cash) |
| `unit/test_suitability.py` | Every suitability rule fires; selling unsuitable holdings is allowed |
| `unit/test_limits_and_gate.py` | Exact boundaries (10.00% allowed, one unit more rejected), non-worsening, malformed orders, bad prices, crashing rules → reject, token tamper checks |
| `unit/test_audit.py` | Tampering, deletion and reordering are detected, in memory and in files |
| `unit/test_execution.py` | Fills reconcile; rejections change nothing; no double fills; a compromised gate is caught by the checker and the engine halts; forged tokens are refused |
| `invariants/test_properties.py` | **Hypothesis** generates thousands of random clients, portfolios, price paths and hostile orders; properties P1–P8 always hold; a guard makes sure the test isn't passing vacuously |
| `adversarial/test_adversarial.py` | 50 clients × 60 days × 4 hostile orders, across 5 seeds, with a crash, a rally and mid-run risk downgrades: zero violations and no halts, while about 26% of orders still legitimately fill. Also covers order spam, splitting a large order into many tiny ones, stale approvals and cross-account orders |

Run everything:
```bash
make install && make test
```
