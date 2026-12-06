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

---

## Phase 3: Autonomous agents, allocation, rebalancing, orchestration

### 10. Phase 2 integration oracle broke after the stale-price change (Decision 1)
- **What happened:** after the engine began valuing holdings with the last known price (Decision 1(b)), the Phase 2 integration test's oracle still valued portfolios with the *raw feed*. It raised `InvariantViolation: cannot value EMEQ` on a day EMEQ's quote was missing.
- **Fix:** the oracle uses the same valuation view the engine uses (`engine.valuation_snapshot`), and for buys it additionally checks the worst case of stale prices. The gate itself was not changed to make the test pass.

### 11. Market-stress estimator biased by its first observation (statistics bug)
- **What the AI wrote:** the fast and slow EWMA variances of the equity index started from the *first squared return*.
- **Why it was wrong:** one quiet first day makes the slow average almost zero, so for months the fast/slow ratio was huge. In the first 60 days **40 were classed as "stressed" or "crisis"** while the market was calm, and every client was needlessly de-risked.
- **How it was found:** printing the daily market-state log in the first full run, before writing tests.
- **Fix:** both averages start from the *prior* equity-index variance. Full run afterwards: 478 normal and 26 stressed days. Regression test: `test_quiet_start_does_not_flag_stress`.

### 12. Water-filling optimiser could break a group cap (algorithm bug)
- **What the AI wrote:** `waterfill` stopped as soon as no item was "free" any more.
- **Why it was wrong:** two items frozen at their own position caps in different steps can together exceed a shared sector or asset-class cap. A 3,000-case fuzz test found **71 violations (2.4%)**, for example GOLD + OILF = 0.126 against a cap of 0.099.
- **Fix:** every group is re-checked on every pass, all members of a violated group (including frozen ones) are scaled down, and a final enforcement pass can only scale *down*. Measured afterwards: 0 violations in 10,000 fuzz cases and for all 50 clients. Regression: `test_waterfill_fuzz_caps_always_hold`.
- An earlier design flaw (only the unfrozen members of a group were scaled) was spotted by reasoning before any test ran and fixed in the same change.

### 13. Planner bought into breaches and trimmed too late (design flaw)
- **What the AI wrote:** the planner proposed buys on days with a breach, and trimmed only once a weight had already *crossed* its cap.
- **Why it was wrong:** (1) any buy during a breach costs a fee, which lowers NAV and raises the breached weight, so the gate rejected every one. (2) The drift band (2%) was wider than the headroom between the target (0.9 × cap) and the cap, so drift alone produced breaches.
- **Fix:** preventive *near-limit* trims (weight above 0.95 × cap is trimmed back to 0.9 × cap), and no buys on flagged days. Retries fell from 4,328 to 18 and rejections from 13,874 to 5,996. That was still far too many: see 14.

### 14. Corrective trims were silently skipped, leaving clients in breach for months (logic bug)
- **What the AI wrote:** a sell was marked "corrective" only if the corrective cap was *lower than the target*.
- **Why it was wrong:** the optimiser already sets targets at exactly 0.9 × cap. The corrective cap then *equalled* the target, so the trim was treated as an ordinary drift sell and skipped as being inside the drift band. One client (C037) spent 385 of 504 days in breach. In addition, drift sells of *other* holdings on breach days were always rejected (the fee raises the breached weight).
- **How it was found:** the rejected orders were 97% *sells* (5,971 sells against 25 buys), which a buy-side explanation could not account for. A per-client trace of C037 then showed days 12–19 in breach with an empty plan.
- **Fix:** a holding is "corrective" whenever its weight is above its corrective cap. On breach days only exits and corrective sells are proposed. Result: breach client-days **4,702 → 44** and rejections **5,996 → 26**. Regressions: `test_target_at_buffered_cap_still_trims_when_near_limit` and `test_on_breach_days_only_corrective_sells_are_proposed`, plus `test_fee_makes_unrelated_sell_worsen_a_breach`, which shows the gate behaviour behind it.

### 15. Planner proposed buys that a liquidity shock had made unsuitable
- Targets are recomputed every 21 days, but a liquidity shock can make an instrument unsuitable *today*. The gate correctly rejected 12 such buys (`SUIT_LIQUIDITY`).
- **Fix:** the planner pre-checks today's suitability before proposing a buy. The gate still makes the decision. Afterwards there were 0 `SUIT_LIQUIDITY` rejections in the default run.

### 16. Hidden breaches under extreme data, and a "fix" that made things worse
- **What the adversarial test found:** in an extreme scenario (10% missing and 10% stale quotes, stale for up to 15 days, a crash or rally on 2% of days), on **2 client-days** the day's trades made a limit *worse when measured at true prices*. The system never sees those prices.
- **Cause:** SMCAP jumped +29% in one day while its quote was missing. That is far outside the gate's worst-case band (5% × √age), so a breach existed but was invisible. A risk-*reducing* sell of another holding then paid a fee, which nudged the hidden breach up by 2.6 × 10⁻⁶.
- **First attempt (kept):** while any holding is valued at a stale price, defer drift sells and propose only exits and corrective sells. The extreme count stayed at 2; the default scenario stayed at 0.
- **Second attempt (reverted):** also defer preventive trims and ordinary exits on stale days. Measured: **worse**, with 5 cases instead of 2 and breach-days up from 31 to 86, because positions drifted into real breaches. It was reverted, and the reasoning is documented in the code.
- **Outcome:** this is reported as a measured residual risk of valuing with last-known prices, not hidden. The test asserts that every such case (1) involves a breach that was hidden by missing or stale data, (2) is fee-sized (< 0.01 percentage points) and (3) is rare (≤ 0.1% of client-days). The default and three other seeds show 0 cases.

### 17. Small mistakes in AI-written tests
- A test meant to show "only the breached holding may be sold" used a portfolio in which the *other* holding was also in breach (58% against a 10% position cap). The test failed for the right reason, and the scenario was rebuilt.
- A test used `report.order`, a field that `ExecutionReport` does not have (the API was guessed rather than read). It was fixed to use `report.fill` and `report.order_id`.

---

## Final safety review (before Phase 4)

### 18. "A sell is always safe" was a false assumption in the gate (design flaw, the cause of entry 16)
- **What the AI wrote (Phase 3, Decision 1):** `LIM_STALE_ROBUST` checked *buys* against the worst case of stale prices, but let every *sell* through with the comment "Sells reduce exposure and are not blocked".
- **Why it was wrong:** every trade, including a sell, pays a fee. The fee lowers NAV, which raises the weight of *every other* holding. If a holding has no fresh quote, its true price is unknown, and its true weight may already be above its cap. A sell of anything else then makes that hidden breach worse. Both residual cases had exactly this shape:
  - **C020, day 29:** SMCAP had no quote; its true price was +29% (40.02 → 51.75). A *corrective* trim of EMEQ worsened the hidden SMCAP position breach.
  - **C046, day 31:** EMEQ had no quote and was over its cap at true prices. Two *exit* sells (GOLD, LGBANK) worsened it.
  - In both cases the change was 2.6 × 10⁻⁶ or less, purely from fees.
- **Can it be removed without weakening the gate?** Only by *strengthening* it. With no bound on how far an unquoted price can jump, that holding's true weight can be anywhere up to 100%, so no fee-paying trade can be proven non-worsening. The minimal rule that restores the guarantee is: **no trade at all while any holding lacks a fresh price**. When every holding has a fresh quote, the valuation equals the market price (the simulator's fresh quotes are true prices), so the existing rules become exact.
- **Fix:**
  - New gate rule `LIM_STALE_UNVERIFIABLE`, under the new `GateConfig.stale_holdings_policy = "fail_closed"`, which is now the default.
  - New independent post-trade invariant **I10**: a fill while any holding lacked a fresh price halts the engine.
  - Portfolio managers propose nothing on such days (`Plan.frozen`).
  - The old behaviour is kept as the explicit opt-in `"worst_case_band"`, for comparison only.
- **Attempts measured before settling (entry 16):**
  - (a) Deferring drift sells on stale days: still 2 cases.
  - (b) Also deferring trims and exits: 5 cases and *more* breaches.
  - (c) The fail-closed gate rule: **0 cases in every scenario**.
- **Measured cost (fail_closed vs worst_case_band):**

  | Scenario | Trade-caused breach days | Passive breach client-days | Longest passive episode | Frozen client-days |
  |---|---|---|---|---|
  | Default | 0 vs 0 | 33 vs 18 | 5 vs 2 days | 3,472 vs 0 (13.8%) |
  | Extreme, 504 days | **0 vs 5** (1 created + 4 worsened) | 6,131 vs 88 | 479 vs 14 days | 21,642 of 25,200 |

  Median return, volatility and drawdown are within 0.15 points on normal data.
- **Unresolved, documented limitation:** with heavily degraded data, fail-closed keeps the zero-trade-breach guarantee but cannot cure *passive* breaches while frozen. 41 of 50 clients had passive breaches; one lasted 479 days. Neither mode guarantees both properties under such data. Fail-closed is the default because a trade must never cause a breach.
- **Regression tests:**
  - `tests/unit/test_fail_closed_stale.py` reproduces both cases in miniature: approved and worsening under the band mode, refused under fail-closed; also I10 and the frozen plan.
  - `test_regression_original_two_residual_cases_under_worst_case_band` reproduces the exact original C020/29 and C046/31 events end to end.

### 19. Corrective sells rounded down to zero units (logic bug, found by the new breach-episode metric)
- **What happened:** the new "longest passive breach" metric showed a **35-day** episode on seed (2024, 99) with *normal* data. Client C038 was 0.01–0.05 percentage points over a 2% commodity limit. The trim needed less than one unit, `floor()` gave 0, and no order was ever proposed.
- **Fix:** corrective sells round *up*, still capped by the order-size limit and by the quantity held. Longest episode on that seed went from 35 to 1 day; default-scenario passive breach-days from 60 to 33. Regression: `test_small_corrective_sell_rounds_up_instead_of_to_zero`.

### 20. A property test that looked strong but had no power (repeat of lessons 3 and 9)
- The new true-price property test passed for the fail-closed gate. Its *negative control* (the same checker against the old band mode, which is known to be unsafe) at first also found **0** true-price violations. The 26 "violations" it reported were from a different, fail-closed-only assertion.
- **Cause:** the generator produced mostly-cash portfolios with tiny positions, so even a 10× hidden jump almost never crossed a cap.
- **Fix:** a generator with real holdings (2–14% each, several near typical caps) and ordinary daily moves. Measured afterwards:
  - fail-closed: 0 violations in 300 examples, with 399 fills (184 of them on days with unquoted symbols) and 191 fail-closed refusals;
  - band mode: **8** violations.
- Both the non-vacuity thresholds and the negative control are now asserted in the test.

### 21. Small mistakes in AI-written tests during the review
- The first miniature reproductions held 30% in GOVB against a 10% position cap, so the gate (correctly) rejected the trades for an unrelated reason. The portfolios were rebuilt within all caps.
- Four Phase 3 unit tests in `test_valuation_fallback.py` asserted the *old* default (sells allowed with stale valuations). Their assertions were kept unchanged, and the gate mode they test (`worst_case_band`) is now named explicitly. Fail-closed has its own tests.

---

## Phase 4: Reproducible execution and submission

### 22. A `make clean` target that could delete far more than intended (unsafe command)
- **What the AI wrote:** `clean: rm -rf $(OUT)`. If `OUT` were overridden to empty or to `.`, it would delete the wrong tree.
- **Detection:** the Claude Code safety check blocked the command as an unsafe variable-based delete.
- **Fix:** the target was removed entirely. Output goes to the git-ignored `out/`, which users can delete by hand. No delete commands remain in the Makefile.

### 23. Docker image unusable with a host volume (wrong assumption)
- **What the AI wrote:** a hardened image running as a dedicated non-root user.
- **What happened:** `docker run -v "$PWD/out:/app/out" wealthpilot` failed with `PermissionError: [Errno 13] Permission denied: '/app/out/audit_adaptive.jsonl'`, because the host directory was owned by a different uid. This is exactly the command an evaluator would type.
- **Fix:**
  - The image runs as root by default, and `/app/out` is writable by anyone.
  - README and the Makefile recommend `--user "$(id -u):$(id -g)"`.
  - The CLI now probes the output directory first and exits with code 2 and a hint, instead of crashing after the simulation.
- **Regression tests:** `test_unwritable_output_location_exits_2_with_hint`; the Docker end-to-end test runs with a mounted folder.

### 24. Exit-code handler that would mislabel internal bugs as "bad input" (error-handling flaw)
- **What the AI wrote:** the first `run.py` caught `ValueError/TypeError/KeyError` around the *whole* run and printed "INPUT ERROR (exit 2)".
- **Why it was wrong:** a genuine bug inside the simulation would then be reported as the user's fault, with the safety-relevant exit code hidden.
- **Fix:** only loading and building the scenario converts these exceptions to `ConfigError`. Anything else crashes with a traceback (non-zero exit).
- **Regression tests:** the parametrized `test_malformed_inputs_exit_2_with_clear_message`, plus the exit-1 tests, which need the simulation errors to propagate.

### 25. Halt reason printed as `True` (small bug)
- **What happened:** the first failure message used `engine.halted`, which is a bool, as the reason.
- **Fix:** the message now quotes the `INVARIANT_VIOLATION` audit payload.
- **Regression test:** `test_halt_by_post_trade_checker_gives_exit_1` checks the stderr text.

### 26. Leftovers found by static analysis, and a lockfile that would fail on other platforms
- `pyflakes` found an unused variable (`navf` in `rebalance.py`) and two unused test imports. All were removed; `pyflakes` is now clean.
- **Hash-pinned lock:** the first `requirements.lock` hashed only the x86-64 wheels. Hypothesis ships platform-specific wheels, so `pip install --require-hashes` would have failed on arm64 (e.g. Apple Silicon Docker). The lock now lists hashes for every published wheel and the sdist. It was verified by installing into a fresh venv; the frozen set was identical.

## Summary
| Phase | Entries | Most serious |
|---|---|---|
| 1 Compliance engine | 1–5 | approval token not bound to price |
| 2 Market and clients | 6–9 | GARCH volatility explosion |
| 3 Agents | 10–17 | corrective trims skipped; hidden breaches under extreme data |
| Safety review | 18–21 | "sells are always safe" (fixed by fail-closed + I10) |
| 4 Submission | 22–26 | Docker mount permission failure; unsafe clean target |

---

## Dashboard extension (branch `feature/wealthpilot-dashboard`, not part of the submitted commit)

### 27. Charts plotted days in alphabetical order (presentation bug, found by looking at screenshots)
- **What the AI wrote:** chart data indexed by day labels as *strings* ("0", "1", ..., "503").
- **What happened:** Streamlit sorted the axis as text (0, 1, 10, 100, 101, ...), so the value and drawdown charts showed false spikes. All automated tests passed; the bug was visible only in a real-browser screenshot.
- **Fix:** a numeric day index, or real dates for uploaded data.

### 28. Run Simulation stayed disabled after loading data (state bug, found by an AppTest)
- **What happened:** the sidebar is drawn before the page. After **Use this dataset** or **Load Sample Data** changed the session, the already-drawn Run button stayed disabled until the next click anywhere.
- **Fix:** `st.rerun()` after the data changes, with the confirmation message carried across. **Regression:** `test_example_upload_validate_confirm_run_and_inspect` asserts the button is enabled immediately.

### 29. An example dataset that exposed a liveness limit of the existing gate
- **What the AI wrote:** the example holdings put 8% in each of three instruments. For one client, that was above its 7% position cap in three places at once.
- **What happened:** 450 rejected corrective sells. The fee of each sell slightly raises the other over-cap weights, and the strict non-worsening rule rejects that. The run was safe (nothing worsened), but that client could never be corrected.
- **Fix:** the example now stays within every cap, apart from one deliberate breach and one unsuitable holding, which are corrected within 1 day. The engine was **not** changed (that would relax a safety rule). The behaviour is pinned by `test_portfolio_starting_with_several_breaches_stays_safe_known_liveness_limit` and documented in `docs/dashboard.md`.

### 30. Weak or wrong tests written by the AI, fixed before commit
- A tamper test edited a JSON line so that it no longer parsed. That tested the parser, not the hash chain. It now changes one value inside a valid record and expects `AuditIntegrityError`.
- A fail-closed test with uploads looked at the *final* portfolio instead of the holdings on each day, so it could not fail. It now replays holdings day by day and asserts no fill on any day a held symbol has no quote.
- A test compared a tuple with a list (it failed although the behaviour was right).
- The audit view read the client from `client_id`, but MONITOR events store it under `client`. Found by checking real payloads before writing the view tests.

### 31. Windows gap in the hash-pinned locks
- `pytest` (and `click`) need `colorama` on Windows. The lock resolver ran on Linux and left it out, so `pip install --require-hashes` would fail on native Windows. That applies to the submitted `requirements.lock` too; Docker, Linux and macOS are unaffected.
- **Fix (this branch only):** `colorama` is pinned with hashes in `requirements-dashboard.lock`. The submitted lock is not changed here.
