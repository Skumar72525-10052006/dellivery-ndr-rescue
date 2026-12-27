"""Local synthetic TMS Digital-Twin stub for integration tests (zero real pilot data).

Reproduces every live-verified quirk from docs/INTEGRATION.md:
- Paginated GET /v1/ndr?status=open&page=P&per_page=N and ?awb=
- Scripted HTTP 429 (numeric seconds or HTTP-date Retry-After), 5xx, timeouts
- Commit-then-drop (applies write + timeline, then raises httpx.ReadTimeout)
- A -> B -> A Idempotency-Key cached-response trap (TMS-Q1)
- Per-AWB opt-out scope (TMS-Q2)
- ADDRESS_UPDATED & PREPAID_PENDING leaving status == "NDR" (TMS-Q3)
- GET /v1/pincodes/{pin} always returning HTTP 200 with valid/serviceable booleans (TMS-Q4)
- 422 SUNDAY, 422 BAD_PINCODE, 409 OPTED_OUT, 401 unauthorized
"""
from __future__ import annotations

import copy
import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

SYNTH_VALID_PINCODES: frozenset[str] = frozenset({"560038", "110001", "400013", "600001"})
_SIX_DIGIT = re.compile(r"^[0-9]{6}$")


@dataclass
class FaultAction:
    """Injected fault applied to matching requests."""

    kind: str  # "status", "timeout", "commit_then_drop", "redirect"
    status_code: int = 500
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    location: str = "https://evil.example/leak"


@dataclass
class StubShipment:
    awb: str
    brand: str
    status: str
    payment_mode: str
    cod_amount: int
    phone: str
    name: str
    preferred_language: str | None
    address: dict[str, str | None]
    next_attempt: dict[str, str] | None = None
    payment_link: str | None = None
    opted_out: bool = False
    timeline: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "awb": self.awb,
            "brand": self.brand,
            "status": self.status,
            "payment_mode": self.payment_mode,
            "cod_amount": self.cod_amount,
            "address": copy.deepcopy(self.address),
            "next_attempt": copy.deepcopy(self.next_attempt),
            "payment_link": self.payment_link,
            "opted_out": self.opted_out,
            "timeline": copy.deepcopy(self.timeline),
        }


def make_synthetic_ndr(
    *,
    ndr_id: str,
    awb: str,
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    attempt_no: int = 1,
    phone: str = "9876543210",
    city: str = "Bengaluru",
    pincode: str = "560038",
    preferred_language: str | None = "en",
    brand: str = "SynthBrand",
    cod_amount: int = 499,
) -> dict[str, Any]:
    """Build a purely synthetic NDR event matching the live TMS shape."""
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": brand,
        "reason_code": reason_code,
        "courier_remark": "Synthetic test delivery attempt note",
        "attempt_no": attempt_no,
        "attempted_at": "2026-12-26T10:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": cod_amount,
        "customer": {
            "name": "Test Customer",
            "phone": phone,
            "preferred_language": preferred_language,
        },
        "address": {
            "line1": "12 Sample Cross Road",
            "landmark": "Near Demo Park",
            "city": city,
            "pincode": pincode,
        },
        "status": "open",
    }


class SyntheticTmsStub:
    """In-memory MockTransport implementing live-verified TMS quirks."""

    def __init__(self, *, valid_api_keys: set[str] | None = None) -> None:
        self.valid_api_keys: set[str] = valid_api_keys or {"synth-key-a", "synth-key-b"}
        self.ndrs: list[dict[str, Any]] = []
        self.shipments: dict[str, StubShipment] = {}
        self.idempotency_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.faults: dict[str, deque[FaultAction]] = defaultdict(deque)
        self.request_log: list[tuple[str, str, str | None]] = []  # (method, path, idem_key)
        self.transport = httpx.MockTransport(self._handle_request)

    def seed_ndr(self, item: dict[str, Any]) -> None:
        self.ndrs.append(copy.deepcopy(item))
        awb = str(item["awb"])
        if awb not in self.shipments:
            addr = item["address"]
            cust = item["customer"]
            self.shipments[awb] = StubShipment(
                awb=awb,
                brand=str(item.get("brand", "SynthBrand")),
                status="NDR",
                payment_mode=str(item.get("payment_mode", "COD")),
                cod_amount=int(item.get("cod_amount", 499)),
                phone=str(cust["phone"]),
                name=str(cust.get("name") or "Test Customer"),
                preferred_language=cust.get("preferred_language"),
                address={
                    "line1": str(addr.get("line1", "")),
                    "landmark": addr.get("landmark"),
                    "city": str(addr.get("city", "")),
                    "pincode": str(addr.get("pincode", "")),
                },
                timeline=[
                    {
                        "at": str(item["attempted_at"]),
                        "event": "DELIVERY_FAILED",
                        "detail": str(item["reason_code"]),
                    }
                ],
            )

    def inject_fault(self, key: str, fault: FaultAction) -> None:
        """Queue a fault for a path key like 'GET /v1/ndr' or 'POST /v1/shipments/AWB/reattempt'."""
        self.faults[key].append(fault)

    def _pop_fault(self, key: str) -> FaultAction | None:
        q = self.faults.get(key)
        if q:
            return q.popleft()
        return None

    def _now_iso(self) -> str:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    def _handle_request(self, request: httpx.Request) -> httpx.Response:
        parsed = urlparse(str(request.url))
        path = parsed.path
        method = request.method.upper()
        idem_key = request.headers.get("Idempotency-Key")
        self.request_log.append((method, path, idem_key))

        # Auth check
        auth = request.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
        if token not in self.valid_api_keys:
            return httpx.Response(
                401, json={"error": {"code": "UNAUTHORIZED", "message": "Bad key"}}
            )

        fault_key = f"{method} {path}"
        fault = self._pop_fault(fault_key)
        if fault is not None and fault.kind != "commit_then_drop":
            if fault.kind == "timeout":
                raise httpx.ReadTimeout("Simulated read timeout", request=request)
            if fault.kind == "redirect":
                return httpx.Response(302, headers={"Location": fault.location})
            if fault.kind == "status":
                return httpx.Response(
                    fault.status_code,
                    headers=fault.headers,
                    json=fault.body
                    or {"error": {"code": f"ERR_{fault.status_code}", "message": "fault"}},
                )

        # GET /v1/ndr
        if method == "GET" and path == "/v1/ndr":
            qs = parse_qs(parsed.query)
            awb_filter = qs.get("awb")
            if awb_filter:
                matched = [copy.deepcopy(n) for n in self.ndrs if n.get("awb") == awb_filter[0]]
                return httpx.Response(
                    200,
                    json={
                        "data": matched,
                        "page": 1,
                        "per_page": 50,
                        "total": len(matched),
                        "next_page": None,
                    },
                )
            status_filter = qs.get("status", ["open"])[0]
            page = max(1, int(qs.get("page", ["1"])[0]))
            per_page = max(1, int(qs.get("per_page", ["50"])[0]))
            filtered = [n for n in self.ndrs if n.get("status", "open") == status_filter]
            start = (page - 1) * per_page
            chunk = copy.deepcopy(filtered[start : start + per_page])
            next_page = page + 1 if (start + per_page) < len(filtered) else None
            return httpx.Response(
                200,
                json={
                    "data": chunk,
                    "page": page,
                    "per_page": per_page,
                    "total": len(filtered),
                    "next_page": next_page,
                },
            )

        # GET /v1/pincodes/{pin} (ALWAYS HTTP 200 per TMS-Q4)
        if method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.removeprefix("/v1/pincodes/")
            is_valid = bool(_SIX_DIGIT.match(pin))
            is_serviceable = is_valid and (pin in SYNTH_VALID_PINCODES)
            return httpx.Response(
                200,
                json={"pincode": pin, "valid": is_valid, "serviceable": is_serviceable},
            )

        # GET /v1/shipments/{awb}
        if method == "GET" and path.startswith("/v1/shipments/") and path.count("/") == 3:
            awb = path.removeprefix("/v1/shipments/")
            ship = self.shipments.get(awb)
            if ship is None:
                return httpx.Response(
                    404, json={"error": {"code": "NOT_FOUND", "message": "No shipment"}}
                )
            return httpx.Response(200, json=ship.to_dict())

        # POST /v1/shipments/{awb}/{action}
        if method == "POST" and path.startswith("/v1/shipments/") and path.count("/") == 4:
            _, _, _, awb, action = path.split("/")
            ship = self.shipments.get(awb)
            if ship is None:
                return httpx.Response(
                    404, json={"error": {"code": "NOT_FOUND", "message": "No shipment"}}
                )

            if ship.opted_out and action != "opt-out":
                return httpx.Response(
                    409,
                    json={
                        "error": {
                            "code": "OPTED_OUT",
                            "message": "Customer opted out of messages",
                        }
                    },
                )

            # TMS-Q1: cached response returned for reused Idempotency-Key EVEN if state moved to B!
            if idem_key is not None and (token, idem_key) in self.idempotency_cache:
                cached = self.idempotency_cache[(token, idem_key)]
                if fault is not None and fault.kind == "commit_then_drop":
                    raise httpx.ReadTimeout("Simulated lost ACK after cached hit", request=request)
                return httpx.Response(200, json=copy.deepcopy(cached))

            try:
                body = json.loads(request.content.decode("utf-8")) if request.content else {}
            except ValueError:
                return httpx.Response(
                    400, json={"error": {"code": "BAD_JSON", "message": "Invalid JSON"}}
                )

            result = self._apply_write(ship, action, body)
            if isinstance(result, httpx.Response):
                return result

            if idem_key is not None:
                self.idempotency_cache[(token, idem_key)] = copy.deepcopy(result)

            if fault is not None and fault.kind == "commit_then_drop":
                raise httpx.ReadTimeout("Simulated lost ACK after commit", request=request)
            return httpx.Response(200, json=result)

        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": path}})

    def _apply_write(
        self,
        ship: StubShipment,
        action: str,
        body: dict[str, Any],
    ) -> dict[str, Any] | httpx.Response:
        now_iso = self._now_iso()
        if action == "reattempt":
            date_str = str(body.get("date", ""))
            slot = str(body.get("slot", ""))
            try:
                parsed_date = date.fromisoformat(date_str)
            except ValueError:
                return httpx.Response(
                    422,
                    json={"error": {"code": "BAD_DATE", "message": "date must be YYYY-MM-DD"}},
                )
            if parsed_date.weekday() == 6:
                return httpx.Response(
                    422,
                    json={"error": {"code": "SUNDAY", "message": "No deliveries on Sunday"}},
                )
            ship.status = "REATTEMPT_SCHEDULED"
            ship.next_attempt = {"date": date_str, "slot": slot}
            ship.timeline.append(
                {"at": now_iso, "event": "REATTEMPT_SCHEDULED", "detail": f"{date_str} {slot}"}
            )
            return ship.to_dict()

        if action == "address":
            pin = str(body.get("pincode", ""))
            if not _SIX_DIGIT.match(pin):
                return httpx.Response(
                    422,
                    json={"error": {"code": "BAD_PINCODE", "message": "pincode must be 6 digits"}},
                )
            ship.address = {
                "line1": str(body.get("line1", "")),
                "landmark": str(body.get("landmark", "")) or None,
                "city": str(body.get("city", "")),
                "pincode": pin,
            }
            # TMS-Q3: top-level status intentionally stays "NDR"!
            ship.timeline.append({"at": now_iso, "event": "ADDRESS_UPDATED", "detail": pin})
            return ship.to_dict()

        if action == "payment-mode":
            ship.payment_mode = "PREPAID_PENDING"
            ship.payment_link = f"https://pay.synth.example/{ship.awb}"
            # TMS-Q3: top-level status intentionally stays "NDR"!
            ship.timeline.append(
                {"at": now_iso, "event": "PAYMENT_LINK_SENT", "detail": ship.payment_link}
            )
            return ship.to_dict()

        if action == "rto":
            ship.status = "RTO_CONFIRMED"
            for ndr in self.ndrs:
                if ndr.get("awb") == ship.awb:
                    ndr["status"] = "closed"
            ship.timeline.append(
                {
                    "at": now_iso,
                    "event": "RTO_CONFIRMED",
                    "detail": str(body.get("reason", "refused")),
                }
            )
            return ship.to_dict()

        if action == "opt-out":
            # TMS-Q2: opt-out applies ONLY to this AWB, NOT other AWBs sharing the same phone!
            ship.opted_out = True
            ship.timeline.append({"at": now_iso, "event": "CUSTOMER_OPTED_OUT", "detail": "STOP"})
            return ship.to_dict()

        return httpx.Response(404, json={"error": {"code": "UNKNOWN_ACTION", "message": action}})
