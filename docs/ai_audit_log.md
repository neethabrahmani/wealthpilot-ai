# AI Assistance Audit Log

This log feeds the mandatory section 8 of `SUBMISSION.md`. Every entry is a real event from the development of this repository.

## Tools used
| Tool | Used for |
|---|---|
| Claude Code (Anthropic), cloud session | Requirements analysis, architecture, code generation, tests, documentation |
| pytest 9.1.1, Hypothesis 6.170.29 | Unit, property-based and adversarial tests (not AI, listed for completeness) |

The candidate reviews and approves each phase. Rules for this project: no fabricated test results or benchmarks, and every AI mistake is recorded here.

---

## Phase 1: Compliance and suitability engine

### 1. Approval token not bound to the traded instrument's price (security flaw)
- **What the AI wrote:** `state_fingerprint()` hashed the client's holdings, the policy and the prices of the symbols *already held*. The price of the symbol *being traded* was left out.
- **Why it was wrong:** an approval for "buy 100 BLUE at 150" would still verify after BLUE moved to 300. The order would then fill at a price the compliance checks never saw. That is a time-of-check vs time-of-use gap.
- **How it was found:** AI self-review of `gate.py`, before any test ran.
- **Fix:** the fingerprint now covers *every* quote in the snapshot, including its `as_of_day`. Regression test: `test_approval_token_bound_to_gate_order_and_state` (the "price of the traded symbol changed since approval" case).

### 2. Rejections with no stated reason (inconsistent definition of "pass")
- **What the AI wrote:** the gate approved only when `result.passed is True`, but `Decision.failures` listed results where `not result.passed`.
- **Why it was wrong:** a buggy rule returning `passed=1` was correctly *rejected* (fail-closed worked), but `failures` was empty. The audit log would show a rejection with no reason, which an auditor cannot explain.
- **How it was found:** the AI-written test `test_broken_rule_causes_rejection_not_approval[TruthyRule]` failed.
- **Fix:** the gate converts any non-boolean `passed` into an explicit failed `RuleResult`, and `failures` uses the same `is not True` test.

### 3. A property test that passed vacuously
- **What the AI wrote:** a Hypothesis test claiming "no unsuitable or non-compliant trade ever executes", using fully random client policies.
- **Why it was wrong:** random policies are so restrictive that **88% of generated scenarios filled no trades at all** (measured with `--hypothesis-show-statistics`). The test passed, but it mostly proved that rejections are safe, which is trivially true.
- **How it was found:** coverage of "events" (scenarios with and without fills) was measured instead of trusting the green result.
- **Fix:** added a second generator for realistic clients (`realistic_policies`, `mostly_cash_portfolios`) and a guard, `test_property_tests_are_not_vacuous`, that fails unless at least 50% of scenarios fill trades and at least 500 fills occur. Measured after the fix: 247 of 300 scenarios had fills, 711 fills in total.

### 4. Wrong test oracle, which exposed a missing authorisation check
- **What the AI wrote:** the 50-client adversarial test checked each fill against the policy of the client whose agent *sent* the order.
- **Why it was wrong:** the hostile agent could tag an order with *another* client's id. The engine filled it for that other client (correctly, as the order was suitable for them), so the oracle compared it with the wrong policy and failed.
- **Real issue uncovered:** the engine had no check that an agent may only trade the account it works for.
- **Fix:** `ExecutionEngine.submit(..., acting_for=client_id)` rejects cross-account orders with `UNAUTHORIZED_CLIENT`. The oracle now uses the order's own client, and the new test `test_agent_cannot_trade_another_clients_account` covers it.

### 5. `assert` used as a runtime safety check
- **What the AI wrote:** `assert ctx.instrument is not None` inside a suitability rule.
- **Why it was wrong:** `python -O` removes assertions, so a safety check must never depend on one.
- **Fix:** replaced with an explicit `if ... return self.fail(...)`. `grep -rn "^\s*assert" src/` now finds nothing.

---

## Phase 2: Market simulator and client generator

### 6. Volatility explosion: GARCH fed with regime-scaled shocks (modelling bug)
- **What the AI wrote:** the GARCH(1,1) variance update used the shock *after* multiplying it by the regime's volatility multiplier: `h' = ω + α·(vol_mult·ε)² + β·h`.
- **Why it was wrong:** the effective persistence becomes `α·vol_mult² + β`. In the "stressed" regime that is 0.08·1.6² + 0.90 = **1.105 > 1**, so variance grows without limit until it hits the safety cap. The first smoke run produced two-year returns of **+948% (LGTECH) and +1,766% (SMCAP)** for assets designed to have roughly 26–40% annual volatility.
- **How it was found:** reading the first two-seed smoke-run output before writing any tests, then deriving the persistence condition by hand.
- **Fix:** GARCH is updated with the *unscaled* shock (plus any crash or rally jump, so turbulence still clusters after a crash). The regime multiplier scales only the realised return. Validated over 40 seeds: T-bill realised volatility is 0.6% and drift 3.1%, against targets of 0.5% and 3.0%.

### 7. Over-stressed default calibration (wrong assumption)
- **What the AI wrote:** default regimes and events where crashes (−6% to −15%) were bigger than rallies (+4% to +9%) at equal frequency, with regime volatility multipliers of 1.6 and 2.5.
- **Why it was wrong:** over 100 seeds the median large-cap equity had a *negative* two-year return and 41% realised volatility. That is not a realistic baseline for measuring portfolio management.
- **Fix:** retuned `config/market.default.json` (crash and rally sizes, multipliers 1.35 and 1.9, market volatility 14%). Measured over 100 seeds: LGTECH volatility 31.7% (median), equity index median two-year return +8.7% (range −55% to +167%), median max drawdown −29%. The market stays deliberately stress-heavy.

### 8. Sampling bias in the client generator
- **What the AI wrote:** when a drafted client failed the feasibility check, the loop redrew *everything*, including the archetype.
- **Why it was wrong:** measured over 20,000 drafts, 34% of "preservation" drafts are infeasible, compared with about 1% for growth. Redrawing the archetype therefore under-represents conservative clients: about 10.8% instead of the configured 15%. The configured weights would quietly not hold.
- **How it was found:** checking acceptance rates per archetype before writing tests, because rejection sampling is a known source of bias.
- **Fix:** the archetype and liquidity need are drawn once per client; only the details are redrawn. Regression test: `test_archetype_mix_follows_weights_without_feasibility_bias` (2,000 clients, each share within ±3.5 points of its weight).

### 9. Property test covered only the "happy" branch (repeat of lesson 3)
- `test_generated_data_is_consumable_by_gate` passed, but Hypothesis statistics showed **100%** of examples took the "approved" branch, because bad quotes are about 1% of the default data. The missing, stale and halted branches were never run.
- **Fix:** the property uses a dirty-data configuration. Measured branch mix: 70.0% approved, 27.3% rejected for a bad price, 2.7% rejected for liquidity.
