# Phase 3 results

Run: `uv run python -m evals.qa`, 2026-11-25, offline (rule router + template answer, no Groq).

**Corpus.** One synthetic personal account, 6 months, 187 transactions (seed 4242). It was
ingested through the real pipeline into `bank_agents_eval` and indexed with the local embedder
(bge-small, 384-dim). Expected answers come from the generator's ground truth.

**Questions.** 25 golden questions (12 aggregate, 13 retrieval-first), plus 8 held-out
questions. The held-out set was written after the first run and never used for tuning.

| Mode | Aggregate | Retrieval-first | Recall | Evidence precision | Overall | Held-out |
|---|---|---|---|---|---|---|
| SQL only | **100%** | 77% | 0.71 | 0.65 | 88% | 100% |
| RAG only | 42% | 85% | 0.73 | 0.50 | 64% | 88% |
| **Routed (hybrid)** | **100%** | **100%** | **0.91** | 0.47 | **100%** | **100%** |

**What the comparison shows**

- **Aggregates need SQL.** Totals, balances and income are exact through the tools. Retrieval
  only gets them when a summary chunk happens to contain the number (42%).
- **Fuzzy questions need retrieval.** Messy merchant strings (`AMZN MKTP`), meaning-based
  matches ("electricity bill" → BESCOM, "streaming" → Netflix/Spotify) and "money friends paid
  me back" are where SQL-only misses.
- **Routing gets both.** It also has the best recall, because SQL and retrieval find different
  rows.
- **Evidence precision is the weak spot** (about 0.5): the evidence includes neighbouring
  rows. The LLM answer picks from it; the template answer lists it.

**Honest caveats**

- **The rule router was tuned on this golden set's failures.** It had 2 routing gaps, plus
  merchant-name, anomaly-type and streaming-alias fixes. The held-out set (100% routed) is the
  fairer number.
- **The LLM router and answer are scored in Phase 4b**, with all LLM evals in one run.

## Groq smoke test (4 calls, synthetic data only)

| Question | Path | Answer |
|---|---|---|
| Groceries in January 2025 | SQL | "You spent ₹5,389.85 on groceries in January 2025, based on 5 transactions." ✓ |
| The transfer to the plumber | — | "Two transfers to Ramesh Plumber: ₹500.00 on 25 Jan 2025 [213] and ₹2,500.00 on 03 Apr 2025 [284]." ✓ (both cited) |

It found three bugs, all fixed and covered by tests:

| Bug | Fix |
|---|---|
| The router's path label didn't match its plan ("retrieval" with only a SQL call, so no retrieval ran) | The path is now derived from the plan's content |
| The router invented filter defaults (₹1–₹1,00,000, an end date) | The prompt now says to leave filters empty unless stated |
| An aggregate answer had no citations | The rows behind a total are now cited |

## Duplicate statements (found by checking the default question)

`ask.py "How much did I spend on groceries in January?"` answered ₹15,822.97 across 20
transactions. The true figure is **₹10,462.98 across 12**: three statements had been saved
twice as different files, because the only duplicate check was identical file bytes. The
copies were:
- regenerated review cases;
- the digital and scanned copies of one AgamiAI statement.

Real users would hit the same problem by downloading a statement twice, uploading a scan of a
saved PDF, or uploading overlapping periods.

**Fix** (`app/db/repo.py`, at save time, per account): each transaction is fingerprinted by
date, debit, credit and running balance (the narration is used when there is no balance).

| Case | What happens |
|---|---|
| Same statement as another file (≥90% of rows match both ways) | The old copy is replaced. A digital original is kept over a scan; the scan run stops with status `duplicate` |
| Overlapping periods | Rows already stored are kept but marked `duplicate_of` the original |

Every reader skips marked rows: the SQL tools, the retrieval index, and free-form SQL (rewritten
to the `transactions_unique` view, the only form the read-only role can read). Deleting an
original turns its copies back into originals, and they are re-indexed.

**Covered by**:
- 6 tests: same file twice, scan kept out, overlap counted once, replacement keeps totals,
  other accounts never merged, pipeline stops cleanly;
- the golden eval, which now uploads the eval account twice before asking anything (same
  scores);
- `scripts/dedupe_existing.py`, which cleaned the existing database (3 duplicate copies
  removed).

After the fix, the default question answers ₹10,462.98 (12 transactions).

## Guardrails (tests)
- **SQL validator:** 19 attack patterns rejected; writes and unlisted tables refused by the
  `bank_ro` role even when the validator is bypassed; statement timeout enforced.
- **Answers:** invented numbers trigger one regeneration and are then rejected (template
  fallback); citations outside the evidence are dropped.
- **Indexing:** one chunk per transaction; re-indexing replaces the chunks.
- **Chat memory:** earlier turns are kept per thread.

**Totals:** 243 tests pass offline.
