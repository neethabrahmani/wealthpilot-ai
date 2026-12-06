# WealthPilot AI — Requirements & Requirement-to-Feature Mapping

**Challenge:** Yubi Engineering Campus Challenge
**Selected problem:** Problem 5 – Autonomous Portfolio Management System
**Authoritative source:** the official Yubi challenge PDF ("Yubi Engineering Campus Challenge: Guidelines & Protocol"). Where this document and the PDF disagree, the PDF wins.
**Working deadline:** Sunday 6 December 2026, 5:00 PM IST. The PDF says only "Sunday, 5:00 PM IST", so this date is an assumption until the campus coordinator confirms it.

---

## 0. Official requirements (copied from the PDF)

### 0.1 Problem statement 5 (verbatim)
> **Autonomous Portfolio Management System:** Engineer multi-agent systems to execute continuous asset management across 50 distinct client accounts over a simulated two-year horizon with zero compliance breaches or unsuitable trades.

The candidate's expanded statement adds that the system must manage each portfolio independently while respecting the client's **investment objectives, risk profile, portfolio constraints and suitability requirements**, and that **every executed trade must be suitable and compliant**.

### 0.2 Selection philosophy
- Evaluation is on real-world systems engineering, not algorithm puzzles.
- Any tech stack is allowed, and AI engineering assistants are permitted.
- The candidate must **defend the architectural decisions live** with Yubi's platform engineering team.

### 0.3 Submission protocol
- **Hard cutoff: Sunday, 5:00 PM IST.** Submissions or commits after this time are automatically disqualified.
- Submit to the campus coordinator:
  1. Candidate full name and college roll number
  2. Selected problem identifier and title, e.g. "Problem 5 – Autonomous Portfolio Management System"
  3. Public GitHub repository URL, or access granted to the reviewer handles
  4. Frozen target Git commit SHA, made at or before the cutoff

### 0.4 Mandatory repository structure
```
<repo>/
├── README.md       # architectural execution flow, and run commands
├── SUBMISSION.md   # problem definition, approach, technical write-up (required template)
├── Dockerfile      # production container definition or pinned lockfile (pyproject.toml)
├── src/            # modular, enterprise-grade codebase
└── tests/          # automated suite: unit, edge-case and invariant tests
```

### 0.5 Non-negotiable technical mandates
1. **One-command execution.** README.md contains a single command (e.g. `make run` or `docker run`) that builds and runs the whole solution on sample evaluation data **within 3 minutes**.
2. **Strict dependency pinning.** The build must be fully reproducible. Unpinned dependencies, or a setup that fails during automated container initialisation, mean **instant failure**.
3. **Empirical proof via invariant verification.** Automated tests must demonstrate the core system invariants. For this problem that means absolute enforcement of compliance boundaries.
4. **Dynamic and adversarial generalisation.** Hardcoded logic, lookup tables or over-fitted solutions are **disqualified**. Solutions are run against out-of-sample data, stress workloads and live opposing agents.
5. **Code freeze after 5:00 PM IST.** No commits to the submitted branch after the deadline. Evaluators check out the exact SHA submitted.

### 0.6 SUBMISSION.md template (strict limit: 800 words)
Header: Problem number and title · Candidate name · Institution and roll number · GitHub link · Target commit hash (7–40 characters).
1. Problem definition
2. Solution approach with use case: step-by-step from the user's point of view; decision trade-offs and rationale
3. User interface design, where applicable
4. System architecture and technical approach: mathematical or domain formulation; choice of data structures, algorithms and frameworks, with justification
5. Invariants, concurrency and edge conditions: guaranteed invariants; edge cases and adversarial scenarios covered by the tests
6. Empirical benchmarks and performance metrics: quantitative results (e.g. Sharpe ratio, risk-adjusted returns, latency, throughput), with all environment parameters and data assumptions stated
7. Trade-off analysis and scalability limits: explicit trade-offs; bottlenecks at 10× scale and how to fix them
8. **AI assistance audit log (mandatory):** every LLM or AI tool used, and **at least one real instance** where AI produced flawed logic, a wrong assumption or a subtle bug, with the diagnosis and fix

### 0.7 Evaluation criteria
| Pillar | Weight | Question asked |
|---|---|---|
| Correctness and system invariants | **35%** | Stays stable under stress tests, unseen inputs and edge cases without breaking safety boundaries? |
| Software engineering rigour and maintainability | **25%** | Cleanly modular, fully reproducible, documented, covered by automated tests? |
| Performance optimisation and quantitative depth | **20%** | Latency, throughput and quantitative estimates statistically validated and robust under dynamic workloads? |
| Technical defence and architectural mastery | **20%** | Can the candidate explain implementation details, defend trade-offs and adapt the system live when constraints change? |

---

## 1. Design decisions (agreed with the candidate)
| Decision | Choice | Reason |
|---|---|---|
| Language | Python 3.12 (Docker), tested on 3.12/3.13 | Fast to build, strong testing tools (pytest, Hypothesis) |
| AI/LLM at runtime | **None.** All agents are deterministic, rule-based and optimisation-based | Reproducible, works offline, no keys or paid services, auditable |
| Money arithmetic | `decimal.Decimal`, whole-unit quantities | Exact ledger reconciliation with no float rounding drift |
| Safety model | **Fail-closed.** A trade executes only with an explicit approval; any error means rejection | The most important invariant: no unsuitable or non-compliant trade ever executes |
| Branching | `main` = stable submission branch; `development` = active work; merge only with the candidate's approval | Protects the frozen submission SHA |
| Personal details | Placeholders in SUBMISSION.md, filled in by the candidate | Never invent personal data |

---

## 2. Requirement-to-feature mapping

### A. Core problem
| ID | Requirement | Feature / component | Phase |
|---|---|---|---|
| A1 | Multi-agent system | Agents with separate roles: **Market Data agent**, a **Portfolio Manager agent** per client (proposes orders), **Risk agent**, **Suitability and Compliance agent** (has veto power), **Execution agent**, and an **Orchestrator** running the daily loop | 3 |
| A2 | 50 distinct client accounts | Seeded client-profile generator covering risk profile, objective, horizon, liquidity need, sector and symbol exclusions, concentration caps, cash floor, allowed asset classes and complex-product permission. Can also load clients from JSON/CSV | 1 (models), 2 (generator) |
| A3 | Simulated two-year horizon | Seeded market simulator: about 504 trading days, several asset classes, regime switching, fat tails and crash scenarios | 2 |
| A4 | Continuous management | Daily loop: observe → measure drift and risk → propose → check suitability and compliance → execute → verify invariants → audit | 3 |
| A5 | Individual objectives and risk profiles | Per-client strategic asset allocation from risk profile and objective; drift-band rebalancing; trade sizes always clipped to policy headroom | 3 |
| A6 | **Zero compliance breaches** | **Pre-trade compliance gate** that checks the whole portfolio as it would be after the trade, plus a **post-trade invariant checker** that rolls the trade back and halts the run if anything slips through | **1** |
| A7 | **Zero unsuitable trades** | **Suitability engine** checking instrument risk against client risk, exclusions, complex products, horizon, liquidity and allowed asset classes | **1** |
| A8 | Passive breaches caused by price moves | *Non-worsening rule:* a trade may never create a breach or make an existing one worse. A trade that reduces a passive breach is allowed. The Portfolio Manager must schedule corrective trades | 1 (rule), 3 (scheduling) |
| A9 | Auditability | **Append-only, SHA-256 hash-chained audit trail** recording every proposal, each rule's result, the approval or rejection reason, and each fill, with a tamper check | **1** |
| A10 | Fail-closed safety | Any exception, missing or stale price, unknown symbol, invalid quantity or malformed order is **rejected**. Execution requires an approval token that only the gate can issue | **1** |

### B. Mandatory repository structure
| Requirement | Feature | Phase |
|---|---|---|
| README.md | Architecture, execution flow diagram, one-command run, test commands | 1 (stub) → 4 |
| SUBMISSION.md | 8-section template, ≤800 words, placeholders for personal details | 4 |
| Dockerfile + pinned lockfile | `python:3.12-slim` image, `pyproject.toml` and `requirements.lock` with exact pins | 1 (lock) → 4 (Docker) |
| src/ | `src/wealthpilot/` package split into domain, compliance, execution, audit, market, clients, agents, simulation and reporting | 1 → 3 |
| tests/ | `tests/unit`, `tests/invariants` (Hypothesis properties), `tests/adversarial`, and later `tests/simulation` | 1 → 4 |

### C. Non-negotiable technical mandates
| ID | Mandate | Feature | Phase |
|---|---|---|---|
| C1 | One command, under 3 minutes | `make run` / `docker run` running 50 clients × 504 days, printing wall-clock time | 4 |
| C2 | Strict pinning | Exact `==` pins for every direct and transitive dependency; no network calls at runtime | 1 → 4 |
| C3 | Invariant proof | Hypothesis property tests: no executed trade breaks any suitability or compliance rule; cash ≥ floor; no shorts; ledger reconciles; audit chain verifies; rejections never change state; determinism | **1** → 3 |
| C4 | Out-of-sample and adversarial generalisation | Everything driven by config and seed; nothing hardcoded per client; held-out seeds; stress scenarios (crash, volatility spike, liquidity shock); adversarial order fuzzing | 1 (fuzzing) → 3 |
| C5 | Code freeze | Merge `development` → `main` only after approval and before 5:00 PM IST; record the SHA | 4 |

### D. SUBMISSION.md sections and their evidence
| Section | Evidence source |
|---|---|
| 1–3 Problem, approach, UI | CLI report and a static summary (UI optional, after the core is tested) |
| 4 Formulation | Constraints written as linear inequalities on post-trade weights; target allocation and rebalancing maths |
| 5 Invariants | Mapped one-to-one to tests in `tests/invariants` and `tests/adversarial` |
| 6 Benchmarks | Measured results only: return, volatility, Sharpe ratio, max drawdown, turnover, approved vs rejected orders, breaches (target 0), runtime and client-days per second, across several seeds |
| 7 Scalability | Profile at 10× clients; identify the bottleneck and the remedy |
| 8 AI audit log | `docs/ai_audit_log.md`, kept up to date during development |

### E. How the grading weights shape priorities
1. Correctness and invariants (35%): the compliance engine and property tests are built **first** (Phase 1).
2. Engineering rigour (25%): typed modular code, pinned build, full test suite run after every component.
3. Quantitative depth (20%): multi-seed measured statistics compared against a baseline.
4. Defence (20%): rules are data-driven and pluggable, so constraints can be changed live.

---

## 3. Delivery phases
| Phase | Scope |
|---|---|
| **1** ✅ | Compliance and suitability engine: domain models, suitability engine, pre-trade gate, post-trade invariant checker, approval/rejection, audit trail, adversarial tests |
| **2** ✅ | Synthetic market simulator (504 days) and client-profile generator (seeded) |
| **3** ✅ | Agents and orchestrator (50 clients × 504 days), allocation, risk, rebalancing, metrics |
| **4** ✅ (awaiting approval) | Dockerfile, `make run`, README, SUBMISSION.md, benchmarks; freeze only after the candidate approves |
| Optional | Frontend or dashboard, only after the core engine is tested |
