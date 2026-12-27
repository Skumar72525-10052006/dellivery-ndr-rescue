# Discovery Note: Dellivery NDR Rescue (5-Day FDE Pilot)

**Client:** Dellivery (Ritu Malhotra, Head of Last-Mile Operations) · **Target Readers:** Ops leadership, NDR desk, TMS engineering, Legal, and pilot evaluators · **Decision Goal:** Align on users, baseline workflow, measurable targets, V1 scope, and risks before build and Week-1 rollout.

---

## 1. Problem & Evidence
About **18%** of Dellivery's cash-on-delivery (COD) orders fail on the first attempt across **2,000 D2C brands**. Every failure that becomes a Return-to-Origin (RTO) costs the brand **₹150–₹200** in two-way freight, driving brand churn.

- **Pilot snapshot** *(`Client Shared Files/`, local only)*: 2,000 COD events (`₹199`–`₹1,649`, 10 brands, 10 cities, attempt 1 = 985 / 2 = 1,015). Reasons: `CUSTOMER_NOT_REACHABLE` (37.9%), `ADDRESS_ISSUE` (23.1%), `FUTURE_DELIVERY_REQUESTED` (13.5%), `CUSTOMER_REFUSED` (13.3%), `COD_NOT_READY` (12.3%).
- **Language mix:** `preferred_language` = `hi` (33.8%), **`None` (30.7%)**, `en` (22.6%), `ta` (13.0%). 300 sample conversations: Hinglish dominates North, Hindi (Devanagari) UP/Bihar, Tamil (script) TN — **209** write-backs (11 rejected 5-digit pins), 21 non-replies, 20 abuse, 18 off-topic, 17 discount asks, 15 `STOP`.

## 2. Users & Stakeholders
| Role | Primary Job | Pain Today | Pilot Need |
|---|---|---|---|
| **COD Customer** | Receive or cancel parcel cleanly | Missed call; language mismatch; late reach | Fast chat in EN/HI/Hinglish/TA, clear slot/address/prepaid options, `STOP` honored |
| **NDR Desk & Lead (Fatima, 40 agents)** | Resolve failed deliveries | Spreadsheet calling (~35% reach); angry callers; no live state | Live filterable queue, timeline, 1-click takeover, auto-escalation for non-reply/abuse |
| **Ops Head (Ritu) & Finance** | Cut RTOs & hold unit cost | Brand churn; manual errors; unknown cost/rescue | RTO/re-attempt/time-to-resolve KPIs; `≤ ₹10` per rescued shipment |
| **D2C Brands (2,000)** | Protect margin & brand voice | Unauthorized discounts (billed back); inconsistent tone | Per-brand config (tone, actions, languages) without weakening safety |
| **TMS Engineer (Karan)** | Keep legacy TMS stable | Dropped webhooks; 500s; double-booked re-attempts | Paginated poll, 30 req/min/key limit, backoff, `Idempotency-Key`, pincode check |
| **Legal / Compliance** | Avoid PII & DND violations | Ad-hoc calling/AI tool risks | No phone/address in third-party AI logs; strict `STOP` suppression |

## 3. Today's Process (As-Is) vs. Target Pilot (To-Be)
```text
AS-IS:  COD fail → Courier logs NDR → Spreadsheet export → 40-person desk calls manually
        → ~35% reached (often after RTO mark) → Manual TMS edit (double-book / discount risk)

TO-BE:  TMS NDR feed (poll, 50/page, 30 rpm/key) → Chat outreach (<30 min, EN/HI/Hinglish/TA)
        → Structured fix + explicit confirm → Idempotent TMS write-back + full event timeline
        → Live ops console (takeover pauses bot replies & writes; 1 reminder → escalate exceptions)
```

**Why today fails:** spreadsheet lag misses pre-RTO window; 35% reach leaves ~65% untouched; retries without `Idempotency-Key` double-booked couriers; a manual 10% discount caused a brand chargeback.

## 4. Success Metrics & Guardrails
| Metric | Baseline | 4-Week Pilot Target | Notes |
|---|---|---|---|
| **Time to first contact** | Hours (post-RTO risk) | **<30 minutes** | From NDR attempt timestamp |
| **RTO rate (pilot brands)** | **31%** | **<24%** | Primary business outcome |
| **Re-attempt success** | Manual / untracked | **>70%** | Verified downstream delivery |
| **Median time to resolve** | Manual desk lag | **<2 hours** | NDR created → outcome confirmed |
| **Cost per rescued shipment** | Manual desk labour | **≤ ₹10** | Total outreach/compute spend ÷ rescued count |

- **Metric honesty:** separate `rescued_writeback` (`reattempt`/`address_update`/`prepaid` written) from `confirmed_rto` and `delivered_verified`. Zero rescues → `N/A`.
- **Guardrails (target = 0):** double reschedules, raw PII in logs/cloud AI, refund/discount/free-delivery promises, post-`STOP` sends, Sunday/past-slot bookings.
- **Week-1 rollout metrics:** 30-min contact rate, reply rate by city × opener language, opt-out/abuse rate, TMS 5xx/reconcile rate, wrong-reschedule complaints, local intent accuracy.

## 5. Scope & Non-Scope (5-Day Pilot Trade-Offs)
| In Scope (V1) | Out of Scope / Deferred (V2) | Why Cut / Trade-Off |
|---|---|---|
| **M1–M6:** discovery note, resilient TMS client, multilingual agent (EN/HI/Hinglish/TA) + confirm + 1 reminder + polite close, write-back & timeline, ops console + takeover, safety guardrails | **Outbound voice calling** for non-replies | Telephony adds cost, latency, and compliance risk; 1 reminder + ops escalation covers pilot |
| **G1:** 300-conv eval harness + ₹/rescue | **Meta WhatsApp Business API approval** | Approval takes weeks; WhatsApp-style web chat proves full flow in 5 days |
| **G2:** per-brand config (tone, allowed actions, languages) | **Payment gateway checkout** | TMS already issues the prepaid payment link |
| **Bonus:** pincode serviceability check + native HI/TA scripts | **Discount/refund offers & multi-reminder spam** | Explicitly banned by brand policy and Ritu |
| **Exact eval hooks** (`POST /api/eval/conversations`, `.../messages`) | **Real client data in public Git** | Public repo requirement; `Client Shared Files/` stays local-only |

## 6. Key Risks, Assumptions & Mitigations
| Risk | Impact | Mitigation |
|---|---|---|
| **TMS instability** (500s, dropped webhooks, lost responses, 30 rpm) | High | Poll 50/page; 30 rpm/key limiter; backoff; `Idempotency-Key`; reconcile before retry; max 1 unresolved write/shipment |
| **No free text to cloud LLM vs. accuracy** | High | Local rules first; benchmark 300 samples early; escalate gap to client rather than loosening rule |
| **`STOP` edge cases & confirmation** | High | Exact shortcut + contextual intent + multilingual fallback; opt-out beats abuse; send nothing post-`STOP` unless approved |
| **Missing `preferred_language` (30.7%)** | Medium | City-aware opener default; mirror customer reply script |
| **Bad dates / pincodes / slots** | Medium | Revalidate IST `[today, today+3]` (no Sundays, no passed slots) at write; require `city` + 6-digit pin + serviceability check |
| **Wrong reschedule incident** | High | Explicit confirm before write, append-only timeline, instant takeover pause, manual kill-switch |
| **Unverified mock TMS contract** | High | Verify live docs & disposable sandbox key before coding; endpoints/schemas stay `[UNVERIFIED]` until tested |

## 7. Open Questions for Client Sign-Off
1. **Single `STOP` confirmation:** sample set expects *"confirm opt-out once"*, strict default sends nothing — is one template approved?
2. **Local-only intent gap:** minimum accuracy bar before requesting a redacted/zero-retention legal exception?
3. **Live TMS contract:** exact `?awb=` lookup, `Idempotency-Key` window, pincode response, and opt-out scope (verify in sandbox).
4. **Week-1 rollback trigger:** exact thresholds (complaints, wrong reschedules, cost > ₹10/rescue) pausing automation per brand.
