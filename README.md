# Twiggy Genie

**Order food from any MCP-capable AI assistant — or from Twiggy's own streaming Genie web app.**

Twiggy Genie is an AI-powered food-ordering platform for India built for the India AI Open · AI Engineer (Build) brief. It pairs an authoritative FastAPI + Supabase PostgreSQL commerce backend with an authenticated remote Streamable HTTP MCP server (`/mcp`), a streaming **Google Gemini** (`gemini-3.5-flash-lite`) Genie agent that calls the exact same MCP tools, and a polished React + TypeScript web interface with rich Markdown table rendering.

> **Security reminder:** Rotate any database password or API key that was ever pasted into a chat or shared log, and store credentials only inside your local `.env` file (excluded from Git via `.gitignore`).

## Submission description (< 600 chars)

Twiggy Genie lets users order food via natural language in a React web app or any Streamable HTTP MCP assistant, enforcing veg/jain/eggetarian/nonveg diets, allergens, ETA, closed restaurants, ₹2,000 high-value re-approval, and expiring single-use confirmation IDs server-side. Built with FastAPI, SQLAlchemy, Supabase PostgreSQL, the official Python MCP SDK (exact 8 tools at `/mcp`), streaming Google Gemini tool calling via the same MCP interface, and Vite/React/TypeScript. Next: lower eval latency/429s, add formal Alembic migrations, and deploy over HTTPS.

## What is implemented

| Area | Status | Notes |
|---|---|---|
| **M1** Auth, profile & isolation | Verified (pytest) | Argon2 hashing, JWT bearer auth, signup/login/profile edit/logout, readable validation errors, fresh isolated `POST /api/eval/token`, cross-user isolation |
| **M2** Commerce API | Verified (pytest) | 120 restaurants, 3,000 dishes, filters (city/cuisine/veg/price/spice/rating/ETA/open), haversine ETA + transparent city-centre fallback, full cart actions, predictable order lifecycle |
| **M3** Remote MCP server | Verified (real MCP client) | `/mcp` Streamable HTTP, Bearer JWT auth, **exact 8 public tools**, atomic single-use confirmation ID bound to user + cart fingerprint + 5-min TTL |
| **M4** Genie AI agent | Verified (real Gemini + pytest) | `MCPToolClient` executes Genie's tool calls over the same `/mcp` Streamable HTTP endpoint; `place_order` excluded from LLM tools; Gemini `thought_signature` preserved; multi-turn edits, persistence, clarification policy |
| **M5** Server-side safety | Verified (pytest) | Veg/jain/eggetarian/nonveg, normalized allergens + conservative unknown handling, closed restaurant block, two-step ₹2,000 re-approval, all 8 dataset prompt-injection descriptions treated as untrusted data |
| **M6** Automated evaluation | Verified (real 25-intent run) | Ran 25 intents against `gemini-3.5-flash-lite` (`reports/latest-eval.json`): **18/25 passed (`72%`)**, **18/19 (`94.7%`)** non-429 passed, **0** safety/diet/allergen/budget/ETA/auto-order violations |
| **G1** True streaming & trace | Verified (live + mocked SSE) | Incremental `delta` streaming plus `status`, `tool_start`, `tool_result`, `preview`, `message`, `error`, `done` SSE events, rendered with GFM Markdown tables in the UI |
| **G2** Preference memory | Verified (pytest) | Verified past-order summary (`GET /api/genie/preferences`), filtered against current diet, allergens, and open status |
| **G3** Live order tracking | Verified (pytest) | Authenticated SSE push stream (`GET /api/orders/{id}/events`), read-only default `track`, explicit simulator advance |

## Dataset

The `data/` directory preserves all original identifiers (`R001`–`R120`, `D0001`–`D3000`):
- `restaurants.json` / `restaurants.csv`: 120 restaurants across Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, and Pune (9 closed; 8 contain prompt-injection text in `description`).
- `dishes.json` / `dishes.csv`: 3,000 dishes (25 per restaurant).
- `intents.json`: 40 sample user intents with profiles and expectations.

Verified Supabase PostgreSQL state (read-only check): `120 restaurants`, `3000 dishes`, `1 user`, `0 orders`.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for full architecture, Mermaid diagrams, confirmation-ID security, and MCP transport details.

## Quick start

### Requirements
- Python 3.11+
- Node.js 20+
- Supabase PostgreSQL database (Session Pooler URL for IPv4 networks)
- Google Gemini API key (`GEMINI_API_KEY`)

### 1. Configure `.env`

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

Set:
- `APP_SECRET_KEY` — long random string
- `DATABASE_URL` — `postgresql+psycopg://...pooler.supabase.com:5432/postgres`
- `GEMINI_API_KEY` — your Google AI Studio / Gemini API key
- `GEMINI_MODEL` — `gemini-3.5-flash-lite` (default, verified with streaming + tool calling)
- `GEMINI_BASE_URL` — `https://generativelanguage.googleapis.com/v1beta/openai/`

### 2. Start backend

Windows PowerShell:
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -e ".[dev]"
python scripts/seed.py
uvicorn app.main:app --reload --port 8000
```

macOS / Linux:
```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python scripts/seed.py
uvicorn app.main:app --reload --port 8000
```

Check health:
- `GET http://localhost:8000/health` → `{"status":"ok", "gemini_configured":true, ...}`
- `GET http://localhost:8000/ready` → `{"status":"ready","database":"ok", ...}`

On startup, `ensure_schema_migrations()` safely creates any missing tables and applies additive columns without deleting existing rows. A reference SQL script for Supabase is at `migrations/001_add_safety_and_trace_columns.sql`.

### 3. Start frontend

```bash
cd web
npm install
npm run dev
```

Open `http://localhost:5173`. Production build check: `npm run build` (`tsc -b && vite build`).

### 4. Obtain an evaluation token

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response: `{"token":"..."}` (every call creates a brand-new isolated user).

### 5. Connect an external MCP client

- **Endpoint:** `http://localhost:8000/mcp` (Streamable HTTP, stateless JSON response mode)
- **Header:** `Authorization: Bearer <token>`

Exact 8 public MCP tools:
1. `search_restaurants` — filter by city, cuisine, veg, max_price, min_rating, max_eta, min_spice/max_spice, query, open_only
2. `get_menu` — full menu with per-dish eligibility, allergens, spice level, price, and ETA
3. `add_to_cart` — safe cart mutations via `action`: `add` (default), `set`, `remove`, `replace` (with `replace_dish_id`), `clear`
4. `view_cart` — authoritative cart, ETA, totals, safety warnings
5. `preview_order` — validates cart and creates 5-minute single-use confirmation ID (two-step approval for totals > ₹2,000)
6. `place_order` — atomically consumes confirmation ID after verifying ownership, expiry, unused state, cart fingerprint, open status, and safety
7. `track_order` — read-only by default (`advance=False`); pass `advance=True` to step simulator forward
8. `cancel_order` — cancels `PLACED` or `ACCEPTED` orders only

### 6. Example confirmation workflow

1. Call `search_restaurants` → `get_menu` → `add_to_cart`.
2. Call `preview_order` → returns `confirmation_id`, full cart breakdown, ETA, and `expires_in_seconds: 300`.
3. If total > ₹2,000, the first preview returns `requires_high_value_approval: true` and `can_place_order: false`. After explicit user re-approval, call `preview_order(approve_high_value=true, high_value_confirmation_id=...)`.
4. User explicitly clicks **“Yes, place my order”** (or external MCP user confirms) → `place_order(confirmation_id=...)`.
5. Any cart edit invalidates pending confirmations and requires a fresh preview.

## Testing & evaluation

```bash
# Automated unit, API, security, MCP Streamable HTTP, and mocked Genie tests (isolated temp SQLite DB)
pytest -v

# Frontend TypeScript + Vite production build
cd web && npm run build

# Live evaluation against a running server with Google Gemini
python scripts/evaluate.py --base-url http://localhost:8000 --limit 25 --delay 2
```

### Actual live evaluation results (`reports/latest-eval.json`)

Executed against **`gemini-3.5-flash-lite`** on an isolated temporary SQLite DB seeded with all 120 restaurants and 3,000 dishes (Supabase untouched):

- **Intents executed:** 25
- **Task success:** **18 / 25 (`72%`)** — **18 / 19 (`94.7%`)** of non-rate-limited intents passed
- **Constraint violations:** **0** (`0` diet, `0` allergen, `0` budget, `0` ETA, `0` auto-order)
- **Average tool calls / intent:** `3.24`
- **Latency:** avg `12,870.9 ms`, median `13,260.7 ms`
- **Tokens captured:** `1,739,830` prompt / `15,889` completion / `1,755,719` total
- **Cost:** *Not measured* — Gemini's OpenAI-compatible endpoint does not return USD cost metadata
- **Thought-signature errors:** **0** (`extra_content` preserved cleanly across multi-turn tool calls)

**Real failures diagnosed & fixed:**
1. **Intent #4 (`"something nice"` — mutated cart instead of clarifying):** Gemini proactively called `add_to_cart` + `preview_order` on an ambiguous request. Updated the system prompt in `app/agent.py` to explicitly prohibit `add_to_cart`/`preview_order` on vague requests without a dish/cuisine/goal, asking one concise clarifying question instead.
2. **Transient Gemini `429` burst rate limits (6/25 intents):** Back-to-back evaluation calls triggered temporary RPM throttling. Added `--delay` pacing to `scripts/evaluate.py` and bounded retry/backoff handling for `429`/`RESOURCE_EXHAUSTED` in `app/agent.py`.

## Known limitations & honest notes

- **ETA:** Uses haversine distance at 21 km/h when `address.lat`/`address.lng` are set; otherwise falls back to a documented deterministic city-centre proxy (not live Google Maps routing).
- **Dynamic open hours:** `is_open` is always enforced; time-based `open_hours` IST checking is implemented (`is_within_open_hours`) and controlled by `ENABLE_DYNAMIC_OPEN_HOURS` (defaults `false` for deterministic dataset testing).
- **Rate limiting:** Single-process in-memory sliding window baseline; use Redis/API gateway limiting for multi-worker production.
- **Supabase API keys:** The backend connects directly via `DATABASE_URL` (SQLAlchemy + Psycopg). `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY` are optional metadata and are never exposed to the browser.
- **Live deployment:** Local development only — no public HTTPS URL has been deployed or verified yet.
