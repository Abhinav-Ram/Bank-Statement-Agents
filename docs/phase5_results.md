# Phase 5 results: React UI

**Stack:**
- React 18 + Vite + TypeScript (strict);
- Tailwind v4 + DaisyUI 5, themes **corporate** (default) and **dark** with a navbar toggle;
- React Router, TanStack Query;
- Recharts 3, using the dataviz-validated palette (both colour pairs pass every check in light
  and dark);
- API types generated from the backend's OpenAPI schema (`npm run gen:api`).

`npm run build`: clean (TypeScript strict). Charts load only on the pages that use them.

## Pages
| Page | What it does |
|---|---|
| **Upload** | Drag and drop, a cloud-LLM switch with a plain explanation, **4 one-click example statements** (`scripts/make_examples.py` → `data/demo/`), live progress (stage steps; a compact bar on narrower screens) and an "agent steps" timeline with timings |
| **Statements** | List with status badges (needs review, done…), period, account, rows; delete |
| **Statement → Overview** | Stat tiles; LLM or template summary (labelled); spending-by-category bars; income vs spending by month; anomaly cards; top merchants |
| **Statement → Transactions** | Paged, filterable table. Changing a category is remembered for the merchant (toast + "corrected by you") |
| **Statement → Review** | Headline, checks, one card per issue with the **page crop and the row boxed in red**, context rows, suggestion buttons, Keep as printed / Edit values, "Keep all remaining", note, "Apply & re-check" |
| **Statement → Agent timeline** | Every pipeline step of every run, with timings |
| **Ask** | Chat with a streamed answer, path badge (SQL / Retrieval / Hybrid), "LLM answer · numbers checked", citation chips, "How I answered" (tools + retrieved). Settings: mode, cloud LLM, new chat. Example questions |
| **Evals** | Q&A (SQL vs RAG vs routed, offline and with Groq), extraction, categories and anomalies |

## Click-through in the browser (2026-11-25)

The "Statement with a typo" example went through the full loop:
1. Upload → paused in under 1 s.
2. Review card: page crop with the BigBasket row boxed; likely fix "Amount is ₹842.60 debit"
   (the example's answer key).
3. Chose the fix and kept the follow-on totals card → Apply & re-check.
4. The timeline streamed the rest: review → adds up → save → categorise → anomalies → summary →
   index.
5. Overview, transactions (category change and revert), chat ("what did I pay the plumber?" →
   ₹1,200.00, hybrid, cited) and evals all worked.

Also checked: the light/dark toggle, and phone width (375 px) with no sideways scrolling on any
page.

## Bugs found and fixed while clicking through

| Problem | Fix |
|---|---|
| After a reload, a done statement still showed "Needs your review": replaying the progress stream stopped at the *first* terminal event (the earlier pause) | The API ends the stream with an `end` marker only when the newest event is terminal; the UI closes on that marker (API test updated) |
| Pages scrolled sideways on phones | Explicit single-column grids; flex children allowed to shrink; DaisyUI `label` no-wrap replaced; the health tooltip opens leftwards |
| 9 stage steps didn't fit at medium widths | Compact progress bar with the current stage below 1280 px |
| Upload list showed the stored file name (`373c67….pdf`) | Shows the name you uploaded |
| An LLM anomaly explanation invented a cause ("due to a bank error") | Explanation prompt: never guess a cause that isn't in the facts |
| Merchant "LIC OF INDIA" became "LIC OF" | Suffix stripping keeps the suffix when it would leave a dangling OF/AND/& |
| The cloud-LLM hint read as a contradiction | Reworded: what is sent, what is hidden, keep it off for real statements |

## Found in use afterwards (2026-11-26, fixed with tests)

"Most expensive transaction in Northwind Bank" answered "₹2500000" while its citation said
₹25,000.00. The question named a bank, which no pre-built tool filters on, so the router used the
free-form SQL fallback. Four fixes followed:

| Problem | Fix |
|---|---|
| Free-form SQL rows reached the LLM as raw paise ("debit 2500000"), and the number check passed because that number really was in the evidence | Money columns (debit, credit, balance, or any alias naming an amount, total, sum, avg, max, min) are shown in ₹ before the LLM sees them, rounded half up (`display_rows`) |
| `ILIKE '%northwind%'` failed, because psycopg read `%` as a placeholder (we always passed a parameter dict) | Parameters are passed only when there are some |
| The answer refused ("no Northwind data"): the rows didn't show the bank, and the evidence didn't show the query | The free-form SQL evidence now includes the query, so its filters are visible |
| "Most expensive" was ranked over credits too (a ₹95,000 salary) | Router prompt: expensive / spent / paid mean debits; received / earned mean credits |

**Questions about one bank.** "Most expensive transaction in Northwind Bank" was answered right
once and wrong the next time ("top merchant Mehul Trivedi", from another bank). The tools had no
bank filter, because they assumed one account, so it depended on the LLM writing its own SQL.
Fixes:
- Every SQL tool now takes `bank` (part of the name) and `account` (last 4 digits), and says its
  scope in the evidence ("…in Northwind statements").
- `search_transactions` can sort largest first.
- The LLM router is told the saved statements (bank, account, period) and how to ask for the
  biggest transactions.
- The keyword router spots a bank by its distinctive word ("northwind", but not "national" or
  "bank"), and the search is limited to that bank's statements.

It now goes through the same tested tool with or without Groq. There are 7 new tests; the offline
golden Q&A results are unchanged.

**Category totals without a direction.** "List all the salary transactions in Metropolitan Bank"
answered "₹0.00, 0 transactions". The Groq router called `spend_by_category(category=Salary)`
without a direction, the tool assumed debits (money out), and salary is credits. Now a category
total with no direction reports money out and money in as two separate figures, never added
together. The same question now finds 18 salary credits worth ₹11,56,358.55. The keyword router
still passes a direction explicitly, and the offline golden results are unchanged.

**Why the LLM planner picked the totals tool for "list" questions.** "List all the salary
transactions in Metropolitan Bank" always went to `spend_by_category`, even when worded "search
transactions … by category salary". Groq was being called normally; the cause was field order.
Groq writes strict-JSON fields alphabetically, one token at a time. So the plan was written
`category: "Salary"` → `kinds` → `path: "sql"` → … → tool `name` last. By the time the model
chose the tool, the data it had pulled from the question ("Salary") had already decided it.
Rewording the tool descriptions didn't help.

The fix renames the output fields so the decision comes first: `a_intent` (what the user wants,
from the wording) → `b_tool_calls`, each starting with `a_tool` → the filters. No prompt wording
was added. On 8 phrasings (five list questions, two totals, one "biggest") the planner picked
the right tool **3/8 before and 8/8 after**, measured with `evals/route_probe.py`.

The same ordering issue existed in two other outputs, fixed the same way: categorisation
(`a_merchant` before the category) and anomaly explanations (`a_id` before the text).
LLM-only categorisation accuracy stayed at 96.5%: its errors are judgement calls, not ordering.

The intent is shown in the chat under "How I answered" ("Understood as: …").

Re-running the golden Q&A with Groq after this exposed regressions. Most were left over from the
earlier bank-filter change, which hadn't been tested with the LLM planner:

| Problem | Fix |
|---|---|
| The planner filled in a bank and account nobody asked for (the saved statements are listed in the prompt, and those fields sort first); combined with an exact account match ('7930' vs 'XXXXXXXX7930'), every total came back ₹0 | Bank/account filters from the LLM are kept only if the question names them; the account match compares the last 4 digits |
| With the tool chosen from the intent, vague tool descriptions mattered: duplicate and new-recurring questions went to text search or self-written SQL | Each tool description says what it returns (TOTALS or ROWS) and which questions it is for; one prompt line asks for a real intent sentence |
| "₹25,000.00 payment" was searched as 25,00,000 rupees (paise in a rupee field) | An amount argument equal to a question amount ×100 is corrected back |
| Self-written SQL that divided by 100 was converted to ₹ a second time (₹0.18) | Columns the query already divided by 100 aren't divided again |

Golden Q&A with Groq afterwards: totals 100%, retrieval-first 92% (recall 0.80), answers right
96%, held-out 100% / 100%, in 40 Groq calls. The route probe stays at 8/8.

The last miss was "food delivery orders": the planner text-searched "food delivery", which no
narration contains (3 of about 23 orders found). Two fixes:
1. A prompt line: text matches words printed in the narration, so for a concept, name the
   merchants or use the category. The planner now writes `text: "swiggy zomato dominos"`.
2. A safety net in code: a word search that returns fewer than 3 rows also runs the local
   meaning-based search on the question (no extra LLM call; marked `fallback_search` in the
   agent timeline). It wasn't needed here, since fix 1 worked.

**Golden Q&A with Groq after both: every measure 100%** (totals, retrieval-first, answers,
held-out); recall 0.87, cited precision 0.77. "Food delivery" recall went from 0.13 to 0.87; the
search returns at most 20 rows, and there are about 23 orders.

**One rupee style everywhere.** LLM-written text (chat answers, summaries, anomaly explanations)
is rewritten after its number check to ₹1,23,456.78 (Indian grouping, two decimals), so values
can't change, only their formatting. Amounts in words (₹2 lakh) are left alone. Summaries saved
earlier are formatted on the way out of the API.

## Known, not done
- **The health dot calls Groq's model list** on every full page load (cheap, but a network call).
