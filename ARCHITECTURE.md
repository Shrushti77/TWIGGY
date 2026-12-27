# Architecture — Twiggy Genie

## System context

```mermaid
flowchart LR
  U[User] --> W[React + TS Web App]
  U --> EXT[External MCP Assistant]
  W -->|"REST + SSE (/api/genie/chat, /api/orders/:id/events)"| API[FastAPI Backend]
  EXT -->|"Streamable HTTP + Bearer JWT (/mcp)"| MCP["MCP Server (FastMCP, 8 tools)"]
  API -->|"Genie uses MCPToolClient (Streamable HTTP over ASGITransport or MCP_SERVER_URL)"| MCP
  API --> GM[Google Gemini API]
  MCP --> S["Authoritative Commerce Services (app/services/commerce.py)"]
  API --> S
  S --> DB[(Supabase PostgreSQL)]
```

**Single source of truth:** All safety and commerce rules live in `app/services/commerce.py`. REST endpoints, the remote `/mcp` server, and the Genie agent (through `app/mcp_client.py` → `/mcp`) all execute the exact same authenticated business logic.

## Layered project structure

1. **Configuration (`app/config.py`)** — typed Pydantic settings, placeholder and embedding-model detection, CORS allowlist, MCP host settings.
2. **Database (`app/db.py`, `migrations/`)** — SQLAlchemy engine with pooling (`pool_pre_ping`), safe additive column sync (`ensure_schema_migrations`), DB readiness probe.
3. **Models (`app/models.py`)** — `User`, `Restaurant`, `Dish`, `CartItem`, `Order`, `Confirmation`, `Conversation` with foreign keys and composite indexes.
4. **Schemas (`app/schemas.py`)** — Pydantic validation, email normalization, allergen alias normalization (`peanuts`→`peanut`, `milk`→`dairy`, `prawns`→`shellfish`, etc.).
5. **Security (`app/security.py`)** — Argon2 password hashing, expiring HS256 JWT tokens with `iat`/`exp`/`jti`, shared Bearer extraction/verification.
6. **Commerce services (`app/services/commerce.py`)** — centralized diet/allergen eligibility, ETA calculation, open-hours/closed-restaurant guards, cart mutations, preview/confirmation/atomic placement, order lifecycle, preference memory.
7. **MCP Server (`app/mcp_server.py`)** — official Python MCP SDK (`FastMCP`, stateless JSON Streamable HTTP), Bearer auth ASGI wrapper (`MCPBearerAuthApp`), **exact 8 public tools**.
8. **MCP Client Adapter (`app/mcp_client.py`)** — official `streamable_http_client` + `ClientSession`. Uses `MCP_SERVER_URL` when configured or `httpx.ASGITransport` against the mounted `/mcp` app in single-process mode.
9. **Genie Agent (`app/agent.py`)** — Google Gemini OpenAI-compatible async streaming loop (`delta`, `status`, `tool_start`, `tool_result`, `preview`, `message`, `error`, `done`), preserves Gemini `extra_content` (`thought_signature`) across multi-turn tool calls, argument validation, identity-override stripping, loop/error cap, 429 retry/backoff, usage capture, conversation persistence.
10. **HTTP API (`app/main.py`)** — REST endpoints, `DirectMCPDispatchMiddleware` (handles `/mcp` and `/mcp/` without 307 redirects), request correlation IDs (`X-Request-ID`), readable validation error handler, DB error handler, rate limiting, live order SSE tracking.
11. **Frontend (`web/src/App.tsx`, `web/src/api.ts`, `web/src/MarkdownMessage.tsx`, `web/src/style.css`)** — polished login/signup (no `[object Object]` errors), streaming Genie chat with safe React GFM Markdown table rendering, live MCP tool trace, inline confirmation cards (including > ₹2,000 two-step checkbox), cart editing, live order tracking, profile editor.
12. **Tests & Evaluation (`tests/`, `scripts/evaluate.py`)** — isolated temp SQLite fixtures, unit/API/security/adversarial/real-MCP/mocked-agent tests, semantic evaluator.

## Order confirmation security lifecycle

```mermaid
sequenceDiagram
  participant U as User / UI
  participant G as Genie Agent
  participant M as MCP Server (/mcp)
  participant DB as PostgreSQL

  U->>G: "Preview my order"
  G->>M: preview_order (Bearer JWT)
  M->>DB: Verify open status, diet, allergens, single restaurant
  alt Total <= ₹2,000
    M->>DB: Insert Confirmation(id, user_id, sha256_fingerprint, exp=5m, used=false)
    M-->>G: confirmation_id + cart snapshot + ETA
    G-->>U: Show preview card + "Yes, place my order"
  else Total > ₹2,000
    M->>DB: Insert Confirmation(requires_high_value_approval=true, high_value_approved=false)
    M-->>U: Show warning + explicit re-approval checkbox
    U->>M: preview_order(approve_high_value=true, high_value_confirmation_id=p1)
    M->>DB: Atomically consume p1, issue approved Confirmation p2
  end
  U->>M: Click "Yes, place my order" -> place_order(confirmation_id)
  M->>DB: Verify owner, unused, unexpired, unchanged fingerprint, open, safe
  M->>DB: Atomic UPDATE confirmations SET used=true WHERE id=? AND used=false AND expires_at>=now
  M->>DB: Insert Order(PLACED) + delete cart_items
```

Because `place_order` performs an atomic conditional `UPDATE ... WHERE used = FALSE AND expires_at >= now` (`synchronize_session=False`), concurrent double-submissions cannot reuse a confirmation ID. Any cart mutation immediately marks all unused confirmations for that user as `used=True`.

## Identity & safety separation

- **What the user requested** (raw chat prompt) is kept distinct from **what the profile requires** (loaded from DB via JWT).
- **What the model inferred** (proposed tool calls) is strictly validated in `_validate_tool_args()`: unknown tools, `place_order`, malformed JSON, identity-override arguments (`user_id`, `token`, etc.), and self-approved high-value flags are rejected or stripped.
- **What the backend verified** runs deterministically inside `commerce.py` on cart mutation, preview, and final placement.
- **Untrusted data:** Restaurant descriptions (including the 8 dataset prompt-injection rows) are never concatenated into the system prompt and are treated solely as data.

## Streaming (G1), Memory (G2), Tracking (G3)

- **G1 Streaming:** `run_agent_stream()` uses `stream=True` with `stream_options={"include_usage": True}` to emit incremental `delta` chunks alongside structured tool trace events and real token usage metadata supplied by Gemini.
- **G2 Preference memory:** `commerce.get_user_preferences()` summarizes up to 10 past non-cancelled orders for the authenticated user and strictly skips dishes that violate current diet/allergens or belong to closed restaurants.
- **G3 Live tracking:** `GET /api/orders/{id}/track` is read-only by default (`advance=False`) to avoid accidental state mutation on refresh. `POST /api/orders/{id}/track/advance` steps once explicitly. `GET /api/orders/{id}/events?simulate=true` pushes authenticated SSE updates through `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`.

## ETA calculation

`ETA = max(dish.prep_minutes) + travel_minutes`, where `travel_minutes = max(5, ceil(distance_km / 0.35))` (~21 km/h). If `user.address` provides numeric `lat`/`lng`, haversine distance uses those coordinates (`eta_source: "address_coordinates"`). Otherwise it uses a documented deterministic city-centre proxy (`eta_source: "city_centre_proxy"`).

## Evaluation design (`scripts/evaluate.py`)

Runs >= 25 intents from `data/intents.json` against isolated users (`POST /api/eval/token`), inspects authoritative cart/orders/profile state after each chat turn, and computes pass rate, violation counts, tool call averages, average/median latency, failure reasons, token totals, and provider cost (marked *not measured* when incomplete).
