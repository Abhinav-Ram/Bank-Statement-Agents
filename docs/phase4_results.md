# Phase 4 results

**Tests.** 250 pass offline; 7 are API tests:
- upload → event stream → pause → review → resume → done → rows, insights, page image, chat;
- replay with `Last-Event-ID`;
- 404 / 409 / 413 / 415 / 422 cases;
- category correction updates the merchant cache, and delete works;
- `use_cloud_llm=false` makes zero LLM network calls;
- masking happens inside the LLM client;
- the evals endpoint returns the latest file per kind.

## Live run (2026-11-25)
Native API on :8080, Groq on (the default), real local embedder. Synthetic review case
`amount_typo.pdf`, 35 rows.

| Step | What happened |
|---|---|
| Upload → stream | `queued → running → parse → extract_metadata (Groq, 1.4 s) → validate (1 break) → paused` with the headline "1 item likely wrong, 1 to confirm" |
| `GET /review` | Row 9 card; first suggestion "Amount is ₹15,620.00 debit (balance is right)" |
| `POST /resume` | Fix + keep the follow-on totals card. Re-check passed with 0 breaks. Save **replaced the older copy** of the same statement (duplicate detection). Rules categorised all 35 rows. Groq wrote the anomaly explanations and the summary; the local embedder indexed 56 chunks. `done` after 6 s: 3 Groq calls, 2,362 tokens |
| `GET /insights` | Groq narrative and 4 explanations, all numbers checked, e.g. "You were charged ₹3,121.96 twice by Myntra Designs for the same purchase." |
| `POST /chat` (thread `live1`) | "How much did I spend on dining in January 2025?" → ₹5,293.58 (SQL tool, 9 transactions cited). Follow-up **"and on groceries?"** was read correctly through chat memory → ₹10,462.98 (the de-duplicated figure) |
| Web proxy | `localhost:5173/api/health` reaches the native API |

**Groq usage for the live run:** 7 calls.

## Setup change
The API now runs natively, because Apple Vision OCR only works on macOS:

```bash
cd backend && uv run uvicorn app.main:app --port 8080
```

- Docker runs `db` and `web`; the web container proxies to `host.docker.internal:8080`.
- `docker compose --profile docker-api up` starts the old containerised API (digital PDFs only).
- The Phase 0 API container was stopped and removed.

## Not done
- **LangSmith tracing** is wired (runs are named and tagged) but was not tried: no key is set.
- **Token streaming for chat answers**: answers are schema-checked JSON, so the stream carries
  the progress events (route → act → answer), not tokens.
