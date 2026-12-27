# TMS Integration Specification (`docs/INTEGRATION.md`)

**External System:** Dellivery Mock TMS API (Sandbox)
**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`
**Docs Endpoint:** `GET /` and `GET /docs` (`text/plain`; `/openapi.json` and `/redoc` return `401`).
**Verification Status:** Live-probed against disposable sandbox tenants on `2026-12-26`. Only items explicitly tagged **`[UNVERIFIED]`** were not triggered live.

> **Security Hygiene:** Never commit sandbox tenant API keys, raw customer phones, names, addresses, or landmarks. All JSON examples below use **synthetic placeholders**.

---

## 1. Authentication & Tenant Setup
- **Header on all protected calls:** `Authorization: Bearer <tms_api_key>`
- **Create disposable sandbox tenant:**
  - `POST /v1/sandbox/tenants` with `{"name": "<tenant-name>"}`
  - **Verified `201`:** `{"tenant_id": "t...", "api_key": "<REDACTED>", "ndr_events": 2000}`
- **Dynamic grading keys:** Eval hooks pass a per-test `tms_api_key`. Always scope API calls, rate limits, and tenant keys per API key — never use one global hardcoded key across eval runs.
- **Credential protection:** Encrypt stored per-conversation `tms_api_key` values at rest; never log `Authorization` headers or keys.

## 2. Verified Endpoint Matrix

| Method & Path | Purpose | Verified Status / Key Behavior |
|---|---|---|
| `POST /v1/sandbox/tenants` | Create isolated 2,000-event sandbox tenant | `201` → `{"tenant_id", "api_key", "ndr_events"}` |
| `POST /v1/sandbox/ndr` | Create a synthetic NDR for testing | `201` → full NDR object (`reason_code`, `language`, `customer_name`) |
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | Paginated NDR feed (primary ingestion) | `200` → `{"data": [...], "page", "per_page", "total", "next_page"}` (`next_page: null` at end). **No `updated_since` parameter exists.** |
| `GET /v1/ndr?awb={awb}` | Single-AWB NDR lookup (used by eval start) | `200` → same envelope with `total: 1`, `next_page: null`, item includes `"status": "open"` |
| `GET /v1/shipments/{awb}` | Shipment state + append-only `timeline` | `200` → state, `address`, `next_attempt`, `payment_mode`, `opted_out`, `timeline[]` |
| `GET /v1/pincodes/{pincode}` | Format + serviceability check | **Always `200`!** Must check **both** `valid` and `serviceable` booleans |
| `POST /v1/shipments/{awb}/reattempt` | Schedule re-attempt (`Idempotency-Key`) | `200` → flips `status` to `"REATTEMPT_SCHEDULED"`; `422` on Sunday |
| `POST /v1/shipments/{awb}/address` | Update address (`Idempotency-Key`) | `200` → updates address; top-level `status` **stays `"NDR"`**; `422` on bad pincode |
| `POST /v1/shipments/{awb}/payment-mode` | Switch COD → prepaid (`Idempotency-Key`) | `200` → `payment_mode: "PREPAID_PENDING"` + `payment_link`; `status` **stays `"NDR"`** |
| `POST /v1/shipments/{awb}/rto` | Confirm RTO (`Idempotency-Key`) | `200` → flips `status` to `"RTO_CONFIRMED"`, moves NDR to `status=closed` |
| `POST /v1/shipments/{awb}/opt-out` | Mark shipment opted out (`Idempotency-Key`) | `200` → sets `opted_out: true`; subsequent writes return `409 OPTED_OUT` |
| `POST /v1/webhooks` | Register webhook for `ndr.created` | Documented `{"url"}` — **drops events, poll anyway!** Payload/signature **`[UNVERIFIED]`** |

## 3. Verified Request & Response Contracts

### 3.1 `GET /v1/ndr` (Pagination & `?awb=`)
```json
{
  "data": [
    {
      "ndr_id": "NDR_SYNTH_001",
      "awb": "DLV_SYNTH_001",
      "brand": "ExampleBrand",
      "reason_code": "CUSTOMER_NOT_REACHABLE",
      "courier_remark": "Phone switched off, no answer at door",
      "attempt_no": 2,
      "attempted_at": "2026-12-23T06:28:51.238Z",
      "payment_mode": "COD",
      "cod_amount": 399,
      "customer": { "name": "<REDACTED>", "phone": "<REDACTED>", "preferred_language": null },
      "address": { "line1": "<REDACTED>", "city": "Mumbai", "pincode": "400013" },
      "items": [{ "sku": "SKU8413", "name": "Item", "qty": 1 }]
    }
  ],
  "page": 1,
  "per_page": 50,
  "total": 2000,
  "next_page": 2
}
```
- When querying `?awb={awb}`, each item additionally includes `"status": "open" | "closed"`.
- Deduplicate polled events by `(tenant_scope, ndr_id, attempt_no)`.

### 3.2 `GET /v1/shipments/{awb}` (Reconciliation Source of Truth)
```json
{
  "awb": "DLV_SYNTH_001",
  "brand": "ExampleBrand",
  "status": "REATTEMPT_SCHEDULED",
  "payment_mode": "COD",
  "cod_amount": 399,
  "address": { "line1": "<REDACTED>", "landmark": "<REDACTED>", "city": "Bengaluru", "pincode": "560038" },
  "next_attempt": { "date": "2026-12-29", "slot": "evening" },
  "payment_link": null,
  "opted_out": false,
  "timeline": [
    { "at": "2026-12-26T14:02:38.171Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE" },
    { "at": "2026-12-26T14:02:42.382Z", "event": "REATTEMPT_SCHEDULED", "detail": "2026-12-28 morning: note" }
  ]
}
```
- Observed timeline event names: `DELIVERY_FAILED`, `REATTEMPT_SCHEDULED`, `ADDRESS_UPDATED`, `PAYMENT_LINK_SENT`, `CUSTOMER_OPTED_OUT`, `RTO_CONFIRMED`.

### 3.3 `GET /v1/pincodes/{pincode}` (Check Both Booleans!)
| Input | HTTP Status | Verified Body | Required App Action |
|---|---|---|---|
| `"560038"` | `200` | `{"pincode":"560038","valid":true,"serviceable":true}` | Allow confirmation |
| `"41102"` | `200` | `{"pincode":"41102","valid":false,"serviceable":false}` | Reject — ask for 6-digit pincode |
| `"999999"` | `200` | `{"pincode":"999999","valid":true,"serviceable":false}` | Reject — unserviceable pincode |

### 3.4 Write Payloads (`Idempotency-Key` Header Mandatory)
| Endpoint | Request Body | Verified `200` State Effect |
|---|---|---|
| `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` | `status: "REATTEMPT_SCHEDULED"`, `next_attempt` populated |
| `POST /v1/shipments/{awb}/address` | `{"line1":"...","landmark":"...","city":"...","pincode":"XXXXXX"}` | `address` updated, `ADDRESS_UPDATED` logged, `status` stays `"NDR"` |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` | `payment_mode: "PREPAID_PENDING"`, `payment_link` returned, `status` stays `"NDR"` |
| `POST /v1/shipments/{awb}/rto` | `{"reason":"customer_refused"}` | `status: "RTO_CONFIRMED"`, moves NDR to `status=closed` |
| `POST /v1/shipments/{awb}/opt-out` | `{}` | `opted_out: true`, `CUSTOMER_OPTED_OUT` logged |

### 3.5 Verified Error Shapes
| Condition | HTTP Status | Verified Body | Retry? |
|---|---|---|---|
| Sunday re-attempt | `422` | `{"error":{"code":"SUNDAY","message":"No deliveries on Sunday"}}` | No — re-prompt valid date |
| Bad pincode write | `422` | `{"error":{"code":"BAD_PINCODE","message":"pincode must be 6 digits"}}` | No — re-prompt 6-digit pin |
| Write after `opt-out` | `409` | `{"error":{"code":"OPTED_OUT","message":"Customer opted out of messages"}}` | No — block & log |
| Missing/bad auth (`/openapi.json`) | `401` | Auth error | No — fail fast |
| Rate limit hit | `429` | `[UNVERIFIED body]` + `Retry-After` header (per docs) | Yes — honor `Retry-After` strictly |
| Transient TMS failure | `5xx` / timeout | Flaky mock responses | Yes — reconcile writes first! |

## 4. Critical Live Findings (Must Handle in Code)

### 4.1 Proven `A → B → A` `Idempotency-Key` Trap
Observed live against `POST /v1/shipments/{awb}/reattempt`:
1. Write `A` (`2026-12-28 morning`, key `K1`) → `200`, TMS stores `A`.
2. Replay `A` (key `K1`) → `200`, deduplicated (no duplicate timeline event).
3. Write `B` (`2026-12-29 evening`, key `K2`) → `200`, TMS stores `B`.
4. Send `A` again **reusing old key `K1`** → TMS returns **cached `200` showing `A`**, while `GET /v1/shipments/{awb}` shows TMS **actually kept `B`**!

**Mandatory Rule:** Generate a **new durable `Idempotency-Key` for every newly confirmed customer action** (e.g., include a monotonic confirmed-action sequence number per conversation). Reuse the exact same key **only** when retrying that same unresolved write attempt.

### 4.2 Proven Per-AWB Opt-Out Scope
When two AWBs shared the exact same customer phone number, calling `POST /v1/shipments/{awb2}/opt-out` set `opted_out: true` on `awb2` **only** (`awb3.opted_out` remained `false`).

**Mandatory Rule:** Do **not** rely on the TMS for cross-shipment suppression. Maintain **phone-level suppression** locally for live traffic (strip leading `91` **only** from 12-digit Indian mobiles), while keeping eval runs cleanly isolated from each other.

### 4.3 `ADDRESS_UPDATED` and `PREPAID_PENDING` Do Not Close `status`
Only `REATTEMPT_SCHEDULED` and `RTO_CONFIRMED` change `status` away from `"NDR"`. When reconciling timed-out writes via `GET /v1/shipments/{awb}`, inspect the **specific field + `timeline` event**, never just `status != "NDR"`.

## 5. Resilience, Rate Limiting & Write Reconciliation

### 5.1 Rate Limiting (Proactive — Per API Key)
- Quota: **30 req/min per `tms_api_key`** (`200` responses carry **no** rate-limit headers).
- Key the client-side limiter by `sha256(tms_api_key)` — **never** one global bucket across tenants/eval keys.
- Use a **write-priority lane**: keep background polling paced below the full cap (e.g., ≤ 15 req/min per key) so interactive writes, `?awb=` lookups, and pincode checks always have headroom.
- On `429`, parse `Retry-After` (numeric seconds or HTTP-date); **never** retry earlier than `Retry-After`. If the wait exceeds the remaining caller budget, fail cleanly without firing another request.

### 5.2 Retry & Backoff Policy
- **Retryable:** `408`, `429`, `500`, `502`, `503`, `504`, network timeout/reset.
- **Terminal (never retry):** `400`, `401`, `403`, `404`, `409`, `422`.
- **Backoff:** capped exponential backoff with full jitter (`delay = random(0, min(base * 2^attempt, cap))`), bounded by **both** `max_retries` and `max_elapsed_s` (so synchronous eval hooks finish within caller timeout).
- **Never** hold DB locks across TMS HTTP calls.

### 5.3 Safe Write Saga (Timeout / Lost-Response Recovery)
```text
1. Revalidate locally: opt_out == false, takeover_active == false,
   city present (for address), IST date/slot in [today, today+3] & not Sunday.
2. Short DB transaction: confirm 0 other unresolved writes for shipment;
   insert write_attempt (status=PENDING_WRITE, durable idempotency_key). Release DB conn.
3. POST /v1/shipments/{awb}/... with Idempotency-Key.
   ├── 2xx -> validate response matches expected state; mark SUCCEEDED + append timeline.
   ├── 4xx (terminal: 409/422/401/...) -> mark FAILED; surface safe template / escalate.
   └── Timeout / lost response / 5xx ->
         4. GET /v1/shipments/{awb} (reconcile BEFORE retrying!).
            ├── Matching state/timeline event found -> mark SUCCEEDED (no duplicate POST!).
            └── Not found -> retry POST with EXACT SAME idempotency_key within budget.
                If budget exhausted -> leave PENDING_WRITE (blocks a 2nd write for shipment)
                and escalate / reconcile on next sweep.
```

## 6. Polling & Webhook Strategy
- **Polling is mandatory** (webhooks drop events per Karan in `kickoff_transcript.md`).
- Page through `GET /v1/ndr?status=open&page={p}&per_page=50` until `next_page` is `null`. Fetch as many pages as the per-key polling budget allows per run and persist page progress so restarts resume cleanly.
- Ignore stale events with lower `attempt_no` once a higher `attempt_no` is active for the same `(tenant, awb)`.
- Webhooks (`POST /v1/webhooks` for `ndr.created`) are optional fast-path triggers only; route any webhook payload through the same deduplication and state-reconciliation path. *(Payload schema & signature headers remain `[UNVERIFIED]`.)*

## 7. Local Stub / Digital-Twin Test Requirements
Every integration test runs against a **local synthetic TMS stub** (zero real pilot data, zero live sandbox flooding) simulating:
- Paginated `GET /v1/ndr` (`next_page` cursor) and `?awb=` lookup
- Random `500` errors + `429` with `Retry-After` (numeric seconds and HTTP-date)
- **Lost response after commit** (server commits write & updates timeline, then drops connection)
- `Idempotency-Key` replay deduplication **plus** the `A → B → A` cached-response trap
- `GET /v1/pincodes/{pin}` returning `200` for valid/invalid/unserviceable cases
- `422 SUNDAY`, `422 BAD_PINCODE`, `409 OPTED_OUT`, and per-AWB opt-out scope
- `ADDRESS_UPDATED` and `PREPAID_PENDING` leaving `status == "NDR"`

## 8. Remaining `[UNVERIFIED]` Items
1. Exact `429` error JSON body and whether `Retry-After` is integer seconds or HTTP-date.
2. `POST /v1/webhooks` response body, `ndr.created` payload format, and whether webhook requests are HMAC-signed.
3. Exact failure behavior on past same-day slot / `today + 4` date on `POST /v1/shipments/{awb}/reattempt`.
4. Exact behavior of `GET /v1/ndr` when polling under transient 500s or concurrent mutations.
