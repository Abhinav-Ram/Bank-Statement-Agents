# Phase 4 spec: FastAPI endpoints, streamed progress, pause/resume, tracing hooks

## Decisions
- **The API runs natively** (`uv run uvicorn app.main:app --port 8080`), because Apple Vision
  OCR only works on macOS. Postgres and the web UI stay in Docker (the web proxies to
  `host.docker.internal:8080`). A `docker-api` compose profile keeps a containerised API for
  digital PDFs only.
- **Cloud LLM (Groq) is on by default**, as the user decided for Phase 4: `CLOUD_LLM_DEFAULT=true`,
  with a per-request override `use_cloud_llm`.
  - **On:** digit runs that look like account, card or phone numbers are masked (last 4 kept)
    before any Groq call. Narration text, including payee names, still goes to Groq, so upload
    **real** statements with `use_cloud_llm=false`.
  - **Off:** metadata comes from the table (B/F row, row dates), categories from rules and the
    cache, explanations, summaries and answers from templates, and Q&A routing from rules.
    Nothing leaves the machine.
- **One ingestion at a time**: a single background worker thread. This keeps Groq calls
  sequential (rate limits) and memory low on an 8 GB Mac.
- **Events are stored in Postgres** (`ingest_events`), so the progress stream can be replayed
  after a reload or reconnect (`Last-Event-ID`). Paused reviews survive restarts through the
  Postgres checkpointer (connection pool, safe across threads).

## Endpoints

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | DB + LLM status (exists) |
| POST | `/statements` | Upload a PDF (multipart `file`, optional `use_cloud_llm`, default from `CLOUD_LLM_DEFAULT`). Validates it is a PDF ≤ 25 MB, stores it in `data/uploads/`, queues ingestion. Returns `202 {statement_id, status}`. Re-uploading a file that is running or paused returns its current job (`409`) |
| GET | `/statements` | Saved statements + jobs in progress (status, stage, period, counts) |
| GET | `/statements/{id}` | Job status, statement details, reconciliation, dedupe info |
| GET | `/statements/{id}/events` | **SSE**: `node` events (name, ms, info), then a terminal event: `paused` (review headline + counts) · `done` (status) · `duplicate` · `failed`. Replays from the start or from `Last-Event-ID` |
| GET | `/statements/{id}/review` | The current `ReviewRequest` (Phase 2 contract) when paused |
| POST | `/statements/{id}/resume` | Body: `ReviewAnswer`. Resumes in the background (`202`); progress continues on the same event stream |
| GET | `/statements/{id}/transactions` | Rows with category, confidence, source, anomaly flags and `duplicate_of`; `limit`/`offset` |
| GET | `/statements/{id}/pages/{n}` | The page rendered as PNG (`zoom`), for review crops. The UI draws the highlight from the review's `location` |
| GET | `/statements/{id}/insights` | Fact sheet (totals, by category, monthly trend), narrative, anomalies with explanations |
| DELETE | `/statements/{id}` | Delete the statement, its job, file and index. Copies in other statements become originals and are re-indexed |
| PATCH | `/transactions/{id}` | `{category}`: user correction. Updates the merchant cache (a user correction always wins) and re-indexes. Values are corrected in review, not here, so reconciliation stays meaningful |
| POST | `/chat` | `{question, thread_id?, mode?, use_cloud_llm?}` → **SSE**: `route` (path, tools), `act` (counts), then `answer` (text, citations, path badge, sources). The thread id keeps chat memory |
| GET | `/evals` | Latest results per eval kind from `data/evals/` (extraction, phase2, qa), for the eval page |

**Error handling:**
- Errors use JSON `{detail}` with the right status code: 404 unknown id, 409 wrong state
  (e.g. resume when not paused), 413 too large, 415 not a PDF, 422 invalid body.
- An unusable review answer comes back in the next `ReviewRequest.previous_answer_error`,
  following Phase 2.

## Tracing hooks
- **Agent timeline:** every node already records `{node, ms, info}`. These are streamed and
  stored, which is what the UI's agent timeline uses.
- **LangSmith (optional):** setting `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in `.env`
  turns on LangGraph's built-in tracing. Runs are named (`ingest`, `resume`, `chat`) and tagged
  with the statement or thread id. Off by default; nothing is sent unless configured.

## Tests (offline: LLM off, fake embedder, test DB, jobs run inline)
- Upload validation (not a PDF, too large).
- End to end: upload a review case → events → `paused` → `GET /review` → `POST /resume` with
  the suggested fix → `done` → transactions, insights, chat with citations.
- Event replay with `Last-Event-ID`. Resume when not paused → 409. Unknown id → 404.
- A duplicate upload ends with `duplicate`. PATCH category updates the cache. DELETE removes
  everything.
- Masking: account-like digit runs are masked in what would be sent to the LLM.
- `use_cloud_llm=false` makes no LLM client calls. The default follows `CLOUD_LLM_DEFAULT`.
- Live check: one upload and two chat questions with Groq on synthetic data (≈10 calls).
