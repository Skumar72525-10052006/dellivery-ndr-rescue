# Security Architecture & Threat Model (`docs/SECURITY.md`)

Internal security engineering specification for **Dellivery NDR Rescue** (public vulnerability reporting policy lives in root [`SECURITY.md`](../SECURITY.md)). Grounded in [`docs/INTEGRATION.md`](INTEGRATION.md) and [`docs/API_SPECIFICATION.md`](API_SPECIFICATION.md).

---

## 1. Trust Boundaries & Protected Assets

| Boundary | Untrusted Input Crossing In | Key Risk |
|---|---|---|
| **Customer Chat / Eval Messages** | Free-text customer replies (EN/HI/Hinglish/TA) | PII exposure, abuse, `STOP` bypass, discount bait, prompt/XSS injection |
| **Eval Hook API (`/api/eval/*`)** | Dynamic `awb` + `tms_api_key` | Secret leakage, cross-tenant collision, accidental prod-queue pollution |
| **Ops Console (`/api/ops/*`)** | Admin token, filters, manual replies | Unauthorized access, post-`STOP` manual sends, raw PII exposure |
| **External TMS API** | JSON responses, dropped webhooks, `5xx`/timeouts | Spoofed webhooks, malformed bodies, double-writes, per-AWB opt-out gap |
| **Internal Tick (`/internal/tick`)** | Scheduled cron trigger | Unauthorized trigger flooding, duplicate reminders |
| **Public Git Repository** | Commits, PRs, test fixtures, docs | Accidental commit of `Client Shared Files/`, `.env`, or sandbox keys |

**Protected Assets:** `tms_api_key` values, customer phone/name/address/landmark PII, `DATA_ENCRYPTION_KEY` / `PHONE_HASH_PEPPER` / `OPS_ADMIN_TOKEN` / `INTERNAL_TICK_SECRET`, shipment write integrity (zero double-reschedules), and suppression state (`STOP`).

---

## 2. STRIDE Threat Model

| Threat | Concrete Scenario | Mitigation |
|---|---|---|
| **Spoofing** | Caller hits `/api/ops/*` or `/internal/tick` without valid credentials; forged TMS webhook | `Authorization: Bearer` checked server-side with `hmac.compare_digest`; `401` on failure. Webhooks always re-verified via deduplication & TMS state (never blindly trigger writes). |
| **Tampering** | SQL injection in ops filters; customer tries to alter another shipment; brand config disables `STOP` | Parameterized SQLAlchemy queries only; Pydantic v2 validation; conversation-scoped chat tokens; `BrandConfig` schema physically omits safety-override fields. |
| **Repudiation** | Disputed wrong reschedule or unauthorized promise during ops-head review | Append-only `timeline_events` (`INSERT, SELECT` DB role only) records confirmations, writes, retries, reconciliations, takeovers, and opt-outs with `request_id`. |
| **Information Disclosure** | Raw phone/address sent to cloud LLM logs; API key printed in traceback; `Client Shared Files/` committed | **Zero customer free text to cloud LLMs by default**; redacted structured logging middleware; Fernet encryption at rest; masked PII in `/api/ops/*`; `.gitignore` blocks pilot data + secrets; generic error bodies (no stack traces). |
| **Denial of Service** | Oversized message payloads; TMS `429` storm; DB connection exhaustion during slow TMS calls | Request body-size caps; per-`sha256(tms_api_key)` `30 rpm` limiter with write headroom; `max_retries` + `max_elapsed_s` timeouts; zero DB locks held across HTTP calls. |
| **Elevation of Privilege** | Bot replies/writes after ops takeover; ops agent sends after `STOP`; eval hooks left on unintended prod env | Server-side re-check of `takeover_active` and `opt_out` before *every* send and TMS write; `EVAL_HOOKS_ENABLED` explicit flag (`404` when `false`); `is_eval=true` queue & suppression isolation. |

---

## 3. Core Privacy & Compliance Controls

### 3.1 Strict Cloud-LLM Boundary
- **Default rule (`SEC-01`):** **Do not send customer free text to a cloud LLM.** Intent detection, date/slot parsing, pincode extraction, and safety classification execute **locally** in Python.
- **No silent relaxation:** If local accuracy on the 300 sample conversations falls short, escalate the trade-off to the client before enabling any external model.

### 3.2 PII Handling, Encryption & Hashing
- **Encryption at rest:** Encrypt `tms_api_key_enc`, `phone_enc`, `customer_name_enc`, `address_enc`, `payment_link_enc`, `body_enc`, and `payload_enc` using `cryptography` (Fernet/AEAD) with `DATA_ENCRYPTION_KEY` from environment.
- **Indian phone normalization:** Strip non-digits; strip leading `91` **only** from **12-digit** numbers (valid 10-digit Indian mobiles start with `91`); strip leading `0` only from 11-digit numbers.
- **Global live opt-out hash:** `phone_hash = HMAC-SHA256(PHONE_HASH_PEPPER, normalized_10_digit)`. Live suppression (`scope='live'`) applies across all AWBs and rotated keys, compensating for the live-verified per-AWB TMS opt-out scope. Eval traffic uses namespaced `scope='eval:<tenant_scope>'`.
- **Log redaction middleware:** Strip/redact `Authorization`, `X-Eval-Secret`, `tms_api_key`, phone patterns (incl. Unicode digits), names, addresses, landmarks, and raw customer bodies from **all** app, HTTP, and error logs.
- **Ops UI masking:** List views expose only `masked_phone` (e.g., `XXXXXX1521`) and safe `body_preview` — never raw `tms_api_key`.

### 3.3 `STOP`, Takeover & Brand-Safety Invariants
- **`STOP` suppression:** Enforced before **every** outbound message (bot, reminder, manual ops) and TMS write. After `STOP`, send **nothing** unless the client explicitly approves a single opt-out confirmation. Natural-language phrasings (`"stop bhejna band karo"`, `"message mat bhejo"`) and `STOP` inside abusive messages all trigger `OPTED_OUT`.
- **`takeover_active`:** Enforced before **every** automated reply **and** automated TMS write.
- **No false promises:** All automated customer replies render strictly from approved, versioned multilingual templates — zero free-form LLM generation of offers, discounts, refunds, or free delivery.
- **Brand config guard (G2):** `BrandConfig` cannot override `opt_out`, `no_promise`, PII rules, Sunday exclusion, `city` requirement, or confirmation-before-write.

---

## 4. Auth, Headers & Input Hardening
- **Server-side auth only:** Never rely on UI hiding. Ops routes require `Authorization: Bearer <OPS_ADMIN_TOKEN>` (`hmac.compare_digest`); `/internal/tick` requires `INTERNAL_TICK_SECRET`.
- **No `localStorage` persistence for sensitive tokens** if avoidable (keep ops admin token in session/memory on SPA).
- **CORS:** Explicit `ALLOWED_ORIGINS` allowlist (no `*` with credentials).
- **Security headers:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, HTTPS-only (`Strict-Transport-Security` at proxy/edge), CSP on SPA.
- **XSS prevention:** React auto-escaping; never use `dangerouslySetInnerHTML`, `innerHTML`, or `eval()`.
- **Database least privilege:** App role gets `INSERT, SELECT` only on `timeline_events` (no `UPDATE`/`DELETE`).

---

## 5. Abuse Cases (First Security Tests to Write)
1. Call `/api/ops/conversations` with no token or wrong token → `401`.
2. Call `/api/eval/conversations` with `EVAL_HOOKS_ENABLED=false` → `404`.
3. Send manual ops message to an `OPTED_OUT` customer → `409 customer_opted_out`.
4. Send manual ops message without `takeover_active=true` → `409 takeover_required`.
5. Trigger automated reply/write *after* `takeover_active=true` → blocked + timeline event logged.
6. Pass `"stop bhejna band karo"` inside an abusive message → `OPTED_OUT` wins over `CLOSED_ABUSE`.
7. Feed a 10-digit mobile starting with `91` (e.g., `9167021521`) → stays 10 digits, never stripped to 8 digits.
8. Inspect captured logs during a synthetic phone/address/API-key flow → **zero** raw PII or keys present.
9. Supply `allowed_actions` or brand override attempting to disable `opt_out` / `no_promise` → rejected on config load.

---

## 6. Pre-Release Security Checklist
- [ ] `git status` confirms `Client Shared Files/`, `.env`, `.db`, `.log`, and real datasets are absent from repo history.
- [ ] Secret scan passes with zero findings (e.g., `gitleaks dir . --redact --no-banner`).
- [ ] Dependency vulnerability audit passes once lockfiles exist (`pip-audit` / `osv-scanner` / `npm audit`).
- [ ] All 9 abuse-case tests above pass in CI using synthetic fixtures only.
- [ ] All `OPS_ADMIN_TOKEN`, `INTERNAL_TICK_SECRET`, `DATA_ENCRYPTION_KEY`, and `PHONE_HASH_PEPPER` values rotated with high entropy in deployment env.
