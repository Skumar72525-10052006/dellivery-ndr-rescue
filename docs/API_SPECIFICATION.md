# API Specification (`docs/API_SPECIFICATION.md`)

Contract-first HTTP API specification for **Dellivery NDR Rescue**. External TMS sandbox contracts live in [docs/INTEGRATION.md](INTEGRATION.md); database constraints live in [docs/DATABASE_SCHEMA.md](DATABASE_SCHEMA.md).

---

## 1. Global Conventions (`engineering-api-platform-engineer` + `/api-design`)
- **Naming & Dates:** `snake_case` JSON keys everywhere · ISO 8601 UTC timestamps (`2026-12-26T14:02:38Z`) on the wire · delivery `date` fields in `YYYY-MM-DD` evaluated strictly in **`Asia/Kolkata` (IST)**.
- **Content-Type:** `application/json; charset=utf-8`.
- **Correlation:** Echo `X-Request-Id` on every response (generate UUID if caller omits it).
- **Honest HTTP Statuses:** Never return `200 OK` with an error payload.
  - `200` action/read success · `201` created · `400` malformed request · `401` missing/bad auth · `403` forbidden · `404` not found · `409` conflict (opt-out, active takeover, duplicate active conv, unresolved write) · `422` validation failed · `429` rate-limited (`Retry-After` header) · `500` unexpected error · `502`/`503` upstream TMS unavailable.
- **Uniform Error Envelope** *(used on all `/api/ops/*`, `/api/chat/*`, `/internal/*`, and eval error responses)*:
  ```json
  {
    "code": "customer_opted_out",
    "message": "Cannot send messages to an opted-out customer.",
    "details": {},
    "request_id": "req_01j..."
  }
  ```
- **Custom FastAPI `422` Validation Handler (PII Guard):** Override FastAPI's default `RequestValidationError` handler to **strip raw `input` values** (prevents echoing customer free text, phone numbers, or addresses!) and emit the uniform `{code, message, details, request_id}` envelope.
- **Security Headers (All Responses):** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Strict-Transport-Security` (at TLS edge), CSP on SPA, and `Cache-Control: no-store` on `/api/ops/*` and `/api/chat/*`.
- **Versioning & Compatibility:** Eval hooks keep their **exact immutable paths and schemas** (no `/v1` prefix). Ops/chat routes accept additive optional fields without breaking clients; breaking changes require a new version path and migration note.

---

## 2. Authentication & Exposure Matrix

| Route Group | Auth Requirement | Gate / Exposure |
|---|---|---|
| `GET /health/live` | None | Liveness probe (process up only; zero DB/TMS calls, avoids Neon wake loops) |
| `GET /health/ready` | None | Readiness probe (DB `SELECT 1` only; **never** calls TMS!) |
| `GET /health` | None | Alias for `/health/ready` (`200 ok` / `503 degraded`) |
| `POST /api/eval/*` | None during grading *(optional `X-Eval-Secret` when env `X_EVAL_SECRET` / `EVAL_API_SECRET` is set; leave unset during grading)* | Gated by **`EVAL_HOOKS_ENABLED=true`** (returns **`404`**, not `401`/`403`, when disabled) |
| `POST /api/chat/*` | Conversation-scoped `session_token` (`Authorization: Bearer <token>`, stored hashed as `conversations.session_token_hash`, 24h expiry) | Customer WhatsApp-style web chat (rate-limited per IP on session creation) |
| `GET/POST /api/ops/*` | `Authorization: Bearer <OPS_ADMIN_TOKEN>` (`hmac.compare_digest`) | Ops console (`401` on missing/invalid token) |
| `POST /internal/tick` | `Authorization: Bearer <INTERNAL_TICK_SECRET>` (`hmac.compare_digest`) | External cron / worker trigger only |
| `POST /webhooks/tms` | **Unmounted in V1** (`[UNVERIFIED upstream signature]`) | Deferred to V2 until webhook HMAC/secret contract is verified |

---

## 3. Automated Evaluation Hooks *(Immutable Contract)*

> **Do NOT alter paths, request keys, or response shapes.** Enabled only when `EVAL_HOOKS_ENABLED=true`.

### 3.1 `POST /api/eval/conversations`
Starts a conversation for the specified shipment by reading its NDR from the TMS sandbox using the caller-supplied `tms_api_key`.
- **Request:**
  ```json
  {
    "awb": "DLV_SYNTH_001",
    "tms_api_key": "<sandbox-api-key>"
  }
  ```
- **Behavior:**
  1. Queries `GET /v1/ndr?awb={awb}` on TMS with `tms_api_key`.
  2. Stores `tms_api_key` **encrypted at rest** bound to `conversation_id` (never logged, never returned, never exposed in ops views).
  3. Marks `is_eval = true` (isolated from live ops queue and live phone-level `opt_out_records`).
  4. If an **active** conversation already exists for `(tenant_scope, awb)`, returns it idempotently instead of duplicating.
  5. Generates the reason-specific opener in `preferred_language` (or default opener when `null`).
- **Response (`200 OK`):**
  ```json
  {
    "conversation_id": "conv_01j...",
    "messages": [
      { "text": "Hi, we couldn't deliver your COD order today. When can we re-attempt?" }
    ]
  }
  ```
- **Errors:** `404` (eval disabled or AWB not found in sandbox), `422` (missing `awb` / `tms_api_key`), `429` (`Retry-After`), `502` (TMS unreachable after retries).

### 3.2 `POST /api/eval/conversations/{id}/messages`
Delivers one customer message and returns **only after** processing finishes (including pincode check, opt-out call, or TMS write-back + reconciliation).
- **Optional Header:** `X-Request-Id` — if supplied, claimed atomically in `inbound_requests` *before* processing.
- **Request:**
  ```json
  { "text": "Tomorrow morning please" }
  ```
- **Behavior:** Serializes turn via non-blocking `conversations` lease + `fencing_token` (no DB locks across HTTP calls). When the lease is briefly held by a concurrent turn, waits up to a **bounded `2-5 seconds`** before returning `409 conversation_busy` (protects naive graders sending rapid follow-ups). Runs safety/intent rules -> optional TMS check/write (checking `fencing_token` on **both** pre-write and post-write commits!) -> commits reply + timeline -> returns.
- **Response (`200 OK`):**
  ```json
  {
    "messages": [
      { "text": "Please confirm: re-attempt on 2026-12-27 (morning)? Reply Yes to confirm." }
    ]
  }
  ```
- **Post-`STOP` Behavior:** Returns `{"messages": []}` (or the single approved confirmation on the exact `STOP` turn if client approves one). Never sends follow-up messages after `OPTED_OUT`.
- **Errors:** `404` (eval disabled or unknown `conversation_id`), `409` (`conversation_busy` after bounded wait or `unresolved_write_in_progress`), `422` (empty/oversized `text`, raw `input` stripped), `502` (upstream TMS failure unrecoverable within turn budget).

---

## 4. Ops Console Endpoints (`/api/ops/*`, Bearer Auth Required)

### 4.1 `GET /api/ops/conversations`
Paginated live queue with filters. **Masked PII only** (never returns raw phone, full address, or `tms_api_key`).
- **Query Params:**
  - `status` (`OPEN`, `AWAITING_CONFIRMATION`, `PENDING_WRITE`, `RESOLVED`, `RTO_CONFIRMED`, `CLOSED_ABUSE`, `OPTED_OUT`, `ESCALATED_TO_OPS`)
  - `reason_code`, `brand`, `language`, `escalated` (`true`/`false`), `takeover_active` (`true`/`false`), `include_eval` (`false` default)
  - `limit` (default `25`, max `100`), `cursor` (opaque keyset cursor on `(updated_at, conversation_id)`)
- **Response (`200 OK`):**
  ```json
  {
    "data": [
      {
        "conversation_id": "conv_01j...",
        "awb": "DLV_SYNTH_001",
        "brand": "ExampleBrand",
        "reason_code": "ADDRESS_ISSUE",
        "language": "hinglish",
        "state": "ESCALATED_TO_OPS",
        "takeover_active": false,
        "opted_out": false,
        "city": "Pune",
        "masked_phone": "XXXXXX1521",
        "last_message_preview": "Pincode check failed",
        "updated_at": "2026-12-26T14:10:00Z"
      }
    ],
    "next_cursor": null
  }
  ```

### 4.2 `GET /api/ops/conversations/{id}`
Returns conversation metadata, redacted/safe message transcript, current `WriteAttempt` summary, and append-only `timeline_events` ordered by `(occurred_at, event_id)`.
- **Response (`200 OK`):** `{ "conversation": {...}, "shipment": {...}, "messages": [...], "write_attempts": [...], "timeline": [...] }`.

### 4.3 `POST /api/ops/conversations/{id}/takeover`
Enables or releases human takeover. When `active: true`, immediately blocks **both** automated replies **and** automated TMS writes.
- **Request:** `{ "active": true, "note": "Handling via desk call" }`
- **Response (`200 OK`):** `{ "conversation_id": "conv_01j...", "takeover_active": true, "updated_at": "..." }`.

### 4.4 `POST /api/ops/conversations/{id}/messages`
Sends a manual ops agent reply. **Still strictly blocked (`409 customer_opted_out`) if the customer has opted out.** Requires `takeover_active: true` (`409 takeover_required` otherwise).
- **Request:** `{ "text": "Hi, calling from Dellivery support shortly." }`
- **Response (`201 Created`):** `{ "message_id": 42, "sender": "ops", "created_at": "..." }`.

### 4.5 `GET /api/ops/metrics`
Live pilot KPIs separating write-back rescues from RTOs and verified deliveries. Zero-rescue cost returns `null` (never division by zero!).
- **Query Params:** `include_eval` (`false` default), `from`, `to` (ISO 8601 UTC), `brand`.
- **Response (`200 OK`):**
  ```json
  {
    "contacted": 120,
    "resolved": 94,
    "rescued_writeback": 72,
    "confirmed_rto": 14,
    "delivered_verified": 0,
    "escalated": 18,
    "opted_out": 5,
    "rescued_pct": 60.0,
    "median_time_to_resolve_seconds": 840,
    "total_cost_inr": 12.40,
    "cost_per_rescued_inr": 0.1722
  }
  ```

- `POST /api/ops/conversations/{id}/takeover` accepts optional `expected_updated_at` for optimistic concurrency control (`409` on conflicting concurrent toggle).
- `GET /api/ops/conversations` projects `conversations.reason_code`, `conversations.last_message_preview_safe`, and `shipments.phone_last4` directly (zero N-row decryptions per page!). `brand` query param maps to `shipments.brand_id`.
- `GET /api/ops/metrics` enforces a bounded `from`/`to` range cap (default `30` days, max `90` days), excludes shipments later confirmed `rto` from `rescued_writeback`, and notes `delivered_verified` reports `0` in V1 pilot unless a live closed-shipment backfill job is enabled.

---

## 5. Customer Web Chat Endpoints (`/api/chat/*`)
- `POST /api/chat/sessions` — Starts/opens a synthetic demo chat session (IP rate-limited to prevent TMS amplification). Returns `{ "conversation_id", "session_token", "expires_at", "messages" }`; server persists `sha256(session_token)` in `conversations.session_token_hash`.
- `GET /api/chat/sessions/{id}/messages` — Fetches messages for the customer UI (`Authorization: Bearer <session_token>`, `limit` + cursor).
- `POST /api/chat/sessions/{id}/messages` — Sends customer reply (`{"text"}`, optional `X-Request-Id`), returning `{"messages": [{"text"}]}` under the exact same orchestrator, safety, and opt-out rules as `/api/eval/*`.

---

## 6. Internal, Health & Webhook Endpoints
- `GET /health/live` -> `200 {"status": "ok"}` (process up only; no DB/TMS call).
- `GET /health/ready` (and `GET /health` alias) -> `200 {"status": "ok"}` (or `503 {"status": "degraded"}` if DB unreachable; **never** calls TMS).
- `POST /internal/tick` *(Bearer `INTERNAL_TICK_SECRET`)* -> runs bounded NDR poll (never on eval keys), `SKIP LOCKED` live due reminders (IST quiet hours `09:00-20:59`, lease-safe, clearing skipped rows), stale `inbound_requests` reaping, and stuck `PENDING_WRITE` reconciliation. Returns counts only: `{"polled": 0, "dead_lettered": 0, "reminders_sent": 0, "reminders_skipped": 0, "writes_reconciled": 0, "writes_escalated": 0}`.
- `POST /webhooks/tms` -> **Unmounted in V1** (`[UNVERIFIED payload/signature]`). Re-enable only after verifying upstream HMAC/secret contract in V2.

---

## 7. Contract Test Matrix (`/api-contract-testing`)
Run locally against the app with a stub TMS and **synthetic fixtures only**:
1. **Valid success:** `/api/eval/conversations` + multi-turn write-back paths match exact grader JSON keys (no missing/renamed fields).
2. **Validation & nulls:** Missing `awb`, empty `text`, oversized `text`, `null` `preferred_language`, malformed JSON → honest `400`/`422` with uniform error envelope + `request_id`.
3. **Auth & flag gating:** `EVAL_HOOKS_ENABLED=false` → `404` on `/api/eval/*`; missing/bad Bearer token → `401` on `/api/ops/*` and `/internal/tick`.
4. **Conflict & safety:** Manual ops send after `STOP` → `409 customer_opted_out`; manual ops send without takeover → `409 takeover_required`; duplicate concurrent `X-Request-Id` → single execution, replayed cached response.
5. **Upstream drift:** Non-JSON / `500` / dropped-response TMS reply → never parsed as success; triggers reconcile-before-retry; unrecoverable failure returns `502` with uniform error envelope.
6. **Zero-rescue KPI:** `GET /api/ops/metrics` with 0 `rescued_writeback` → `cost_per_rescued_inr: null` (never `500`).
