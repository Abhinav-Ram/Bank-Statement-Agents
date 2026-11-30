# Phase 5 spec: React UI (DaisyUI)

## Look
- DaisyUI 5 on Tailwind v4. Themes: **corporate** (default) and **dark**, with a toggle in the
  navbar. The choice is remembered per browser; the OS preference is used the first time.
- Gradio-inspired habits:
  - input → output layout;
  - one-click **example statements**;
  - progress always visible;
  - clear, labelled sections;
  - readable errors (alert or toast, never a blank screen);
  - copyable outputs.

## Stack
React 18 + Vite + TypeScript, plus:
- React Router;
- TanStack Query;
- Recharts;
- API types generated from the backend's OpenAPI schema (`npm run gen:api` →
  `src/api/schema.d.ts`), so UI and API can't drift;
- `EventSource` for upload progress, and a small `fetch` stream reader for chat (a POST).

## Pages
| Route | What it shows |
|---|---|
| `/` **Upload** | Drop zone + "use cloud LLM" switch (default from the API). **Examples**: cards for the bundled synthetic statements, including one that needs review, with a "Try it" button each. **Live progress**: DaisyUI `steps` for the stages, plus the event timeline with timings. On pause, a "Review now" button; on done, links to the overview and to chat |
| `/statements` | Table of saved and in-progress statements: status badge, bank, account, period, rows. Delete action |
| `/statements/:id` | Tabs, described below |
| `/chat` | Conversation (thread kept per browser, "New chat" button). Each answer shows a **path badge** (SQL / retrieval / hybrid), clickable **citation chips** (date, amount, description), collapsible "how I answered" (tools + sources). Settings: mode (routed / SQL only / RAG only), cloud LLM. Example questions as chips |
| `/evals` | Tabs: **Q&A** (SQL vs RAG vs routed, offline and with Groq), **Extraction** (row and field accuracy, metadata accuracy), **Categories**, **Phase 4b** summary |

**Tabs on `/statements/:id`:**
- **Overview:**
  - stat tiles: income, spending, net, transactions;
  - category donut and monthly trend;
  - narrative, marked LLM or template;
  - anomaly cards.
- **Transactions:**
  - searchable, paged table;
  - category `select` (PATCH, remembered for the merchant);
  - flags, and a duplicate marker.
- **Review** (when paused):
  - headline and the four checks;
  - one card per issue: the **page crop with the row boxed** (page PNG + the `location` bbox
    scaled), the before/flagged/after rows, and buttons for each suggestion;
  - per card: **Keep as printed**, or **Edit** (inline inputs in rupees);
  - **Keep all remaining**, and **Submit**;
  - after submitting, the progress stream continues; a new round shows `previous_answer_error`
    if the answer couldn't be used.
- **Timeline:** every pipeline step with timings and details (the agent timeline).

## Backend additions
- `GET /examples`: bundled example statements (name, description, what to expect).
- `POST /examples/{name}`: upload one exactly like a user file.
- Examples are generated once by `scripts/make_examples.py` into `data/demo/` (synthetic only):
  a clean 3-month account, an overdrawn 1-month account with a C/F row, a statement with a
  printed typo (goes to review), and a scanned copy (OCR).

## Checks
- `npm run build`: TypeScript strict, no errors.
- Click-through in the browser:
  - example upload → progress → review → resume → overview → transactions (category change) →
    chat with citations → evals;
  - dark/light toggle;
  - phone width (no horizontal scroll on the main pages).
