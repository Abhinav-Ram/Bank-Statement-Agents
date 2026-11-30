# Phase 4b results: LLM-inclusive evaluation (Groq, qwen/qwen3.8-27b)

Run: `uv run python -m evals.suite_4b`, 2026-11-25. **12 minutes, 90 Groq calls** (899 of the
day's 1,000 requests left afterwards). Synthetic and AgamiAI data only; every response is cached
in `data/cache/llm/`. Output: `data/evals/20261125_174120_suite4b.json` + `eval_runs`.

**Scope** (trimmed by the user): only the parts that need ground truth. Timings, tokens,
summary and explanation checks, and SQL/RAG-only modes are visible in normal use (every upload
and chat streams them).

## 1. Extraction: Groq reads the statement details

| Set | Statements | Bank, account, period, opening | Closing | Row recall | Calls per statement |
|---|---|---|---|---|---|
| AgamiAI digital (T1+T2) | 10 | **100%** | **100%** | 100% | 1.1 |
| AgamiAI scanned (T1+T2, Apple Vision) | 6 | **100%** | **100%** | 99.9% | 1.3 |
| Synthetic | 3 | 100% | 67% | 100% | 1 |

The one miss, `coral_01`, is an overdrawn account whose closing balance appears only as
"C/F 372.67 Dr" after the table. Groq returned nothing for it, so the closing check couldn't
run. Fix (proposed): read a printed C/F row deterministically, the way B/F is already read for
the opening balance.

## 2. Categorization (6 statements, 368 transactions)

| Mode | Accuracy | LLM calls |
|---|---|---|
| Rules + cache + LLM for leftovers (the app) | **99.2%** | 0: rules covered every row |
| **LLM only** (rules switched off) | **96.5%** | 5 (one batch per 25 new merchants, then cached) |

The LLM alone is a strong fallback for merchants the rules don't know. Its misses are
plausible but wrong: person-to-person UPI as Other Expense or Housing, YouTube Premium as
Health. The shared miss is "REFUND SPLIT" from friends: rules say Refunds, the labels say
Transfers In.

## 3. Q&A: Groq router + Groq answer (33 questions, routed mode)

| | Offline (rules + template) | **With Groq** |
|---|---|---|
| Right evidence found: golden / held-out | 100% / 100% | **92% / 100%** |
| Answer states the right amount, or cites ≥ half of the right rows | 100% / 100% | **84% / 100%** |
| Plan made by the LLM (no rule fallback) | — | 100% |
| Paths chosen | — | SQL 14, hybrid 11 |

There were 4 misses on the golden set and none on held-out:

| Question | What happened | Real problem? |
|---|---|---|
| "Total income in May 2025?" | The router restricted the tool to **Salary**, missing ₹40,000 of freelance income. Answered ₹65,000 instead of ₹1,05,000 | **Yes**, a routing error |
| "Money friends paid me back" | The router used SQL over **Transfers In**, which is empty because those credits are categorised as Refunds. No retrieval | **Yes**: the category confusion plus no retrieval |
| "Which streaming services am I subscribed to?" | Correct answer ("YouTube Premium and Spotify"), citing one transaction per service | No: the metric expects half of all 12 payments cited |
| "Food delivery orders" | The answer summarised and cited a few of about 23 orders | Mostly no: same metric strictness |

## Bugs found before the full run (fixed, with tests)

| Bug | Fix |
|---|---|
| The LLM router guessed retrieval filters: "that transfer to the plumber" was filtered to Refunds summaries, so it found nothing | The LLM's retrieval plan keeps only date filters; empty search calls are dropped |
| Every call reserved 900 output tokens against the ~1,000/min budget (about 1 call a minute) | Per-call caps (350–450 for most calls): about 5 calls a minute |

## Follow-up fixes (done, 2026-11-25; re-run cost 18 Groq calls)

| Fix | Change | Result |
|---|---|---|
| "Income" narrowed to Salary | An LLM tool call may not narrow a generic total ("income", "spent in total") to a category the question doesn't mention (`category_supported`) | Q&A "total income in May" ✓ |
| Friend's "REFUND SPLIT" seen as Refunds | Rule: `REFUND SPLIT` / `SPLIT` → Transfers In (before the refund rule) | Categories, rules path: **99.2% → 100%**; "money friends paid me back" ✓ |
| Closing balance printed only as "C/F … Dr" | A printed C/F row is read deterministically and is authoritative, like B/F (`closing_marker`) | Synthetic closing **67% → 100%**; a statement without C/F still goes to review |
| Strict scoring of "which ones" questions | More than 5 expected rows → pass if every expected merchant is named or cited **and** ≥ 80% of citations are right | Measures what a good answer looks like |

**Q&A with Groq after the fixes:**

| | Golden | Held-out |
|---|---|---|
| Right evidence | **100%** (was 92%) | **100%** |
| Answer right | **100%** (was 84%) | **100%** |
| Retrieval recall | **0.95** (was 0.86) | |

All 7 "which ones" questions name every expected merchant with 100% cited precision.

**Offline (no LLM), same new scoring:** routed answers 92%, held-out 88%. The template answer
cites the whole category (all Utilities for "electricity bill", all Transport for "metro
rides"), so cited precision falls to about 0.5. **The LLM's value shows here:** it narrows the
evidence to the rows actually asked about.

Tests: 259 pass (new ones for each fix).
