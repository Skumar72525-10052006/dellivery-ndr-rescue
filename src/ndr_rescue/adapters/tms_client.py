"""Resilient async client for the Dellivery Mock TMS API.

Implements live-verified contracts and quirks from docs/INTEGRATION.md:
- Per-sha256(api_key) rate limiting (<=15 rpm poll lane, <=30 rpm total)
- Strict Retry-After handling (numeric seconds or HTTP-date)
- Bounded exponential backoff with full jitter inside caller time budget
- Never retries terminal 4xx (400, 401, 403, 404, 409, 422)
- Reconcile-before-retry via GET /v1/shipments/{awb} checking field + timeline
  (ADDRESS_UPDATED and PREPAID_PENDING keep status == "NDR")
- Pincode check always checks BOTH valid and serviceable booleans on HTTP 200
- SSRF guard: pinned base origin and follow_redirects=False so Bearer keys never leak
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import httpx

from ndr_rescue.adapters.rate_limiter import (
    InMemoryKeyRateLimiter,
    hash_api_key,
    parse_retry_after,
)
from ndr_rescue.application.ports import (
    LanguageCode,
    NdrAddressDTO,
    NdrCustomerDTO,
    NdrEventDTO,
    NdrPageDTO,
    PincodeCheckDTO,
    RateLane,
    RateLimiterPort,
    RawNdrRecordError,
    ShipmentStateDTO,
    TimelineEntryDTO,
    WriteActionType,
    WriteResultDTO,
)
from ndr_rescue.domain.errors import (
    TmsAuthError,
    TmsCircuitOpenError,
    TmsError,
    TmsOptedOutError,
    TmsOutcomeUncertainError,
    TmsRateLimitError,
    TmsRetryableError,
    TmsTerminalError,
    TmsValidationError,
)

VALID_REASONS: frozenset[str] = frozenset(
    {
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    }
)
_REASON_MAP: dict[str, str] = {r: r for r in VALID_REASONS}
_LANGUAGE_MAP: dict[str, LanguageCode] = {
    "en": "en",
    "hi": "hi",
    "hinglish": "hinglish",
    "ta": "ta",
}


def _narrow_reason(raw: str) -> str:
    return _REASON_MAP[raw]


def _narrow_language(raw: Any) -> LanguageCode | None:
    if not isinstance(raw, str):
        return None
    return _LANGUAGE_MAP.get(raw.strip().lower())
RETRYABLE_STATUSES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})

_WRITE_ENDPOINTS: dict[WriteActionType, str] = {
    "reattempt": "reattempt",
    "address_update": "address",
    "prepaid": "payment-mode",
    "rto": "rto",
    "opt_out": "opt-out",
}


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    open_until_mono: float = 0.0


def _parse_datetime(raw: Any) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("missing_attempted_at")
    normalized = raw.strip().replace("Z", "+00:00")
    return datetime.fromisoformat(normalized)


def _parse_decimal(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid_cod_amount") from exc
    if value < 0:
        raise ValueError("negative_cod_amount")
    return value


def _parse_ndr_item(item: Any) -> NdrEventDTO:
    if not isinstance(item, dict):
        raise ValueError("row_not_object")
    ndr_id = item.get("ndr_id")
    awb = item.get("awb")
    brand = item.get("brand") or "default"
    reason = item.get("reason_code")
    attempt_no = item.get("attempt_no")
    if not isinstance(ndr_id, str) or not ndr_id.strip():
        raise ValueError("missing_ndr_id")
    if not isinstance(awb, str) or not awb.strip():
        raise ValueError("missing_awb")
    if not isinstance(reason, str) or reason not in VALID_REASONS:
        raise ValueError("invalid_reason_code")
    if not isinstance(attempt_no, int) or isinstance(attempt_no, bool) or attempt_no < 1:
        raise ValueError("invalid_attempt_no")

    customer_raw = item.get("customer")
    if not isinstance(customer_raw, dict):
        raise ValueError("missing_customer")
    phone = customer_raw.get("phone")
    if not isinstance(phone, str) or not phone.strip():
        raise ValueError("missing_phone")
    pref_lang = _narrow_language(customer_raw.get("preferred_language"))

    addr_raw = item.get("address")
    if not isinstance(addr_raw, dict):
        raise ValueError("missing_address")
    line1 = addr_raw.get("line1")
    city = addr_raw.get("city")
    pincode = addr_raw.get("pincode")
    if not isinstance(line1, str) or not isinstance(city, str) or not city.strip():
        raise ValueError("missing_address_fields")
    if not isinstance(pincode, str) or not pincode.strip():
        raise ValueError("missing_pincode")

    status_raw = item.get("status")
    remark_raw = item.get("courier_remark")
    name_raw = customer_raw.get("name")
    landmark_raw = addr_raw.get("landmark")

    reason_code_val: Any = _narrow_reason(reason)
    return NdrEventDTO(
        ndr_id=ndr_id.strip(),
        awb=awb.strip(),
        brand=str(brand).strip() or "default",
        reason_code=reason_code_val,
        courier_remark=str(remark_raw) if isinstance(remark_raw, str) else None,
        attempt_no=attempt_no,
        attempted_at=_parse_datetime(item.get("attempted_at")),
        payment_mode=str(item.get("payment_mode") or "COD"),
        cod_amount_inr=_parse_decimal(item.get("cod_amount", 0)),
        customer=NdrCustomerDTO(
            name=name_raw if isinstance(name_raw, str) else None,
            phone=phone.strip(),
            preferred_language=pref_lang,
        ),
        address=NdrAddressDTO(
            line1=line1.strip(),
            city=city.strip(),
            pincode=pincode.strip(),
            landmark=landmark_raw.strip() if isinstance(landmark_raw, str) else None,
        ),
        status=status_raw if isinstance(status_raw, str) else None,
    )


def _parse_shipment_state(data: dict[str, Any]) -> ShipmentStateDTO:
    timeline_raw = data.get("timeline")
    timeline: list[TimelineEntryDTO] = []
    if isinstance(timeline_raw, list):
        for entry in timeline_raw:
            if isinstance(entry, dict):
                timeline.append(
                    TimelineEntryDTO(
                        at=str(entry.get("at", "")),
                        event=str(entry.get("event", "")),
                        detail=str(entry.get("detail", "")),
                    )
                )
    address_raw = data.get("address")
    address: dict[str, str | None] = {}
    if isinstance(address_raw, dict):
        for key in ("line1", "landmark", "city", "pincode"):
            val = address_raw.get(key)
            address[key] = str(val) if val is not None else None

    next_attempt_raw = data.get("next_attempt")
    next_attempt: dict[str, str] | None = None
    if isinstance(next_attempt_raw, dict) and next_attempt_raw.get("date"):
        next_attempt = {
            "date": str(next_attempt_raw.get("date", "")),
            "slot": str(next_attempt_raw.get("slot", "")),
        }

    payment_link_raw = data.get("payment_link")
    return ShipmentStateDTO(
        awb=str(data.get("awb", "")),
        brand=str(data.get("brand", "default")),
        status=str(data.get("status", "")),
        payment_mode=str(data.get("payment_mode", "")),
        cod_amount_inr=_parse_decimal(data.get("cod_amount", 0)),
        address=address,
        next_attempt=next_attempt,
        payment_link=str(payment_link_raw) if isinstance(payment_link_raw, str) else None,
        opted_out=bool(data.get("opted_out", False)),
        timeline=tuple(timeline),
    )


def is_write_applied(
    action_type: WriteActionType,
    payload: dict[str, Any],
    shipment: ShipmentStateDTO,
) -> bool:
    """Reconcile write outcome using action-specific fields AND timeline events.

    Handles TMS-Q3: ADDRESS_UPDATED and PREPAID_PENDING leave top-level status == "NDR".
    """
    timeline_events = {entry.event for entry in shipment.timeline}
    if action_type == "reattempt":
        expected_date = str(payload.get("date", ""))
        expected_slot = str(payload.get("slot", ""))
        return (
            shipment.status == "REATTEMPT_SCHEDULED"
            and shipment.next_attempt is not None
            and shipment.next_attempt.get("date") == expected_date
            and shipment.next_attempt.get("slot") == expected_slot
        )
    if action_type == "address_update":
        addr = shipment.address
        matches_fields = (
            (addr.get("line1") or "").strip() == str(payload.get("line1", "")).strip()
            and (addr.get("city") or "").strip().lower()
            == str(payload.get("city", "")).strip().lower()
            and (addr.get("pincode") or "").strip() == str(payload.get("pincode", "")).strip()
        )
        return matches_fields and "ADDRESS_UPDATED" in timeline_events
    if action_type == "prepaid":
        return (
            shipment.payment_mode in {"PREPAID_PENDING", "PREPAID"}
            and bool(shipment.payment_link)
            and "PAYMENT_LINK_SENT" in timeline_events
        )
    if action_type == "rto":
        return shipment.status == "RTO_CONFIRMED" and "RTO_CONFIRMED" in timeline_events
    if action_type == "opt_out":
        return shipment.opted_out is True and "CUSTOMER_OPTED_OUT" in timeline_events
    return False


def _extract_tms_error(response: httpx.Response) -> tuple[str, str]:
    try:
        body = response.json()
    except ValueError:
        return (f"HTTP_{response.status_code}", f"TMS returned HTTP {response.status_code}.")
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or f"HTTP_{response.status_code}")
            msg = str(err.get("message") or f"TMS returned HTTP {response.status_code}.")
            return (code, msg)
        code = str(body.get("code") or f"HTTP_{response.status_code}")
        msg = str(body.get("message") or f"TMS returned HTTP {response.status_code}.")
        return (code, msg)
    return (f"HTTP_{response.status_code}", f"TMS returned HTTP {response.status_code}.")


class HttpTmsClient:
    """Pooled async HTTP client implementing TmsGatewayPort with full fault tolerance."""

    def __init__(
        self,
        base_url: str,
        *,
        rate_limiter: RateLimiterPort | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.25,
        max_backoff_seconds: float = 4.0,
        circuit_failure_threshold: int = 5,
        circuit_cooldown_seconds: float = 15.0,
        sleep_fn: Callable[[float], Any] | None = None,
        mono_fn: Callable[[], float] | None = None,
        rng_fn: Callable[[float, float], float] | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc:
            raise ValueError(f"Invalid TMS base_url: {base_url!r}")
        self._base_url = base_url.rstrip("/")
        self._allowed_origin = (parsed.scheme, parsed.netloc)
        self._rate_limiter = rate_limiter or InMemoryKeyRateLimiter()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            follow_redirects=False,
        )
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._cb_threshold = circuit_failure_threshold
        self._cb_cooldown = circuit_cooldown_seconds
        self._sleep = sleep_fn or asyncio.sleep
        self._mono = mono_fn or time.monotonic
        self._rng = rng_fn or random.uniform
        self._circuits: dict[str, _CircuitState] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _circuit(self, api_key_hash: str) -> _CircuitState:
        state = self._circuits.get(api_key_hash)
        if state is None:
            state = _CircuitState()
            self._circuits[api_key_hash] = state
        return state

    def _check_circuit(self, api_key_hash: str) -> None:
        state = self._circuit(api_key_hash)
        now_mono = self._mono()
        if state.open_until_mono > now_mono:
            raise TmsCircuitOpenError(retry_after_seconds=state.open_until_mono - now_mono)

    def _record_success(self, api_key_hash: str) -> None:
        state = self._circuit(api_key_hash)
        state.consecutive_failures = 0
        state.open_until_mono = 0.0

    def _record_failure(self, api_key_hash: str) -> None:
        state = self._circuit(api_key_hash)
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._cb_threshold:
            state.open_until_mono = self._mono() + self._cb_cooldown

    def _raise_for_terminal(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in {401, 403}:
            raise TmsAuthError(tms_status=status)
        code, message = _extract_tms_error(response)
        if status == 409 and code == "OPTED_OUT":
            raise TmsOptedOutError(message=message)
        if status == 422:
            raise TmsValidationError(tms_code=code, message=message)
        raise TmsTerminalError(tms_code=code, message=message, tms_status=status)

    def _backoff_delay(self, attempt: int) -> float:
        cap = min(self._base_backoff * (2**attempt), self._max_backoff)
        return float(self._rng(0.0, cap))

    async def _send_once(
        self,
        method: str,
        path: str,
        *,
        api_key: str,
        api_key_hash: str,
        lane: RateLane,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> httpx.Response:
        self._check_circuit(api_key_hash)
        await self._rate_limiter.acquire(api_key_hash, lane, deadline_monotonic=deadline_monotonic)

        url = f"{self._base_url}{path}"
        parsed = urlparse(url)
        if (parsed.scheme, parsed.netloc) != self._allowed_origin:
            raise TmsTerminalError(
                tms_code="SSRF_BLOCKED",
                message="Outbound TMS URL origin mismatch.",
                tms_status=0,
            )

        headers: dict[str, str] = {"Authorization": f"Bearer {api_key}"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        try:
            response = await self._client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                follow_redirects=False,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            self._record_failure(api_key_hash)
            raise TmsRetryableError(
                code="upstream_tms_timeout",
                message=f"TMS transport error: {type(exc).__name__}",
                http_status=503,
            ) from exc

        if 300 <= response.status_code < 400:
            raise TmsTerminalError(
                tms_code="TMS_REDIRECT_BLOCKED",
                message="Unexpected redirect from TMS refused to protect credentials.",
                tms_status=response.status_code,
            )

        if response.status_code == 429:
            wait = parse_retry_after(response.headers.get("Retry-After"))
            await self._rate_limiter.mark_rate_limited(api_key_hash, wait)
            raise TmsRateLimitError(retry_after_seconds=wait)

        if response.status_code in RETRYABLE_STATUSES:
            self._record_failure(api_key_hash)
            raise TmsRetryableError(
                code="upstream_tms_unavailable",
                message=f"TMS returned transient HTTP {response.status_code}.",
                http_status=502,
                last_status=response.status_code,
            )

        if response.status_code >= 400:
            self._record_success(api_key_hash)
            self._raise_for_terminal(response)

        self._record_success(api_key_hash)
        return response

    async def _request_json_with_retry(
        self,
        method: str,
        path: str,
        *,
        api_key: str,
        lane: RateLane,
        params: dict[str, Any] | None = None,
        deadline_monotonic: float | None = None,
    ) -> dict[str, Any]:
        api_key_hash = hash_api_key(api_key)
        last_exc: Exception | None = None

        for attempt in range(self._max_retries + 1):
            try:
                response = await self._send_once(
                    method,
                    path,
                    api_key=api_key,
                    api_key_hash=api_key_hash,
                    lane=lane,
                    params=params,
                    deadline_monotonic=deadline_monotonic,
                )
                body = response.json()
                if not isinstance(body, dict):
                    raise TmsRetryableError(
                        code="upstream_tms_bad_payload",
                        message="TMS returned non-object JSON payload.",
                    )
                return body
            except TmsRateLimitError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
                if (
                    deadline_monotonic is not None
                    and self._mono() + exc.retry_after_seconds > deadline_monotonic
                ):
                    raise
                # Let the rate limiter enforce paused_until_mono on the next acquire.
            except TmsRetryableError as exc:
                last_exc = exc
                if isinstance(exc, TmsCircuitOpenError) or attempt >= self._max_retries:
                    raise
                delay = self._backoff_delay(attempt)
                if deadline_monotonic is not None and self._mono() + delay > deadline_monotonic:
                    raise
                await self._sleep(delay)

        if last_exc is not None:
            raise last_exc
        raise TmsRetryableError(message="TMS request exhausted retry budget.")

    async def list_open_ndrs(
        self,
        api_key: str,
        *,
        page: int = 1,
        per_page: int = 50,
        deadline_monotonic: float | None = None,
    ) -> NdrPageDTO:
        data = await self._request_json_with_retry(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            lane="poll",
            params={"status": "open", "page": page, "per_page": per_page},
            deadline_monotonic=deadline_monotonic,
        )
        raw_items = data.get("data")
        if not isinstance(raw_items, list):
            raise TmsRetryableError(
                code="upstream_tms_bad_payload",
                message="TMS /v1/ndr response missing data array.",
            )
        events: list[NdrEventDTO] = []
        dead_letters: list[RawNdrRecordError] = []
        for row in raw_items:
            try:
                events.append(_parse_ndr_item(row))
            except ValueError as exc:
                dead_letters.append(
                    RawNdrRecordError(
                        page_number=page,
                        error_reason=str(exc),
                        raw_payload_json=json.dumps(row, ensure_ascii=False, default=str),
                    )
                )
        next_page_raw = data.get("next_page")
        next_page = (
            int(next_page_raw)
            if isinstance(next_page_raw, int) and next_page_raw > 0
            else None
        )
        return NdrPageDTO(
            events=tuple(events),
            dead_letters=tuple(dead_letters),
            page=int(data.get("page", page)),
            per_page=int(data.get("per_page", per_page)),
            total=int(data.get("total", len(events))),
            next_page=next_page,
        )

    async def get_ndr_by_awb(
        self,
        api_key: str,
        awb: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> NdrEventDTO | None:
        data = await self._request_json_with_retry(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            lane="read",
            params={"awb": awb},
            deadline_monotonic=deadline_monotonic,
        )
        raw_items = data.get("data")
        if not isinstance(raw_items, list) or not raw_items:
            return None
        parsed_events: list[NdrEventDTO] = []
        last_err: ValueError | None = None
        for item in raw_items:
            try:
                parsed_events.append(_parse_ndr_item(item))
            except ValueError as exc:
                last_err = exc
        if not parsed_events:
            raise TmsRetryableError(
                code="upstream_tms_bad_payload",
                message=f"Malformed NDR payload: {last_err}",
            )
        return max(parsed_events, key=lambda ev: ev.attempt_no)

    async def get_shipment(
        self,
        api_key: str,
        awb: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> ShipmentStateDTO:
        data = await self._request_json_with_retry(
            "GET",
            f"/v1/shipments/{awb}",
            api_key=api_key,
            lane="read",
            deadline_monotonic=deadline_monotonic,
        )
        return _parse_shipment_state(data)

    async def check_pincode(
        self,
        api_key: str,
        pincode: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> PincodeCheckDTO:
        data = await self._request_json_with_retry(
            "GET",
            f"/v1/pincodes/{pincode}",
            api_key=api_key,
            lane="read",
            deadline_monotonic=deadline_monotonic,
        )
        return PincodeCheckDTO(
            pincode=str(data.get("pincode", pincode)),
            valid=bool(data.get("valid", False)),
            serviceable=bool(data.get("serviceable", False)),
        )

    async def execute_write_with_reconcile(
        self,
        api_key: str,
        *,
        awb: str,
        action_type: WriteActionType,
        payload: dict[str, Any],
        idempotency_key: str,
        deadline_monotonic: float | None = None,
    ) -> WriteResultDTO:
        """Execute a TMS write with mandatory reconcile-before-retry on timeout/5xx.

        Never retries terminal 4xx responses. Reuses the exact same idempotency_key
        only when retrying this same unresolved attempt.
        """
        api_key_hash = hash_api_key(api_key)
        endpoint = _WRITE_ENDPOINTS[action_type]
        path = f"/v1/shipments/{awb}/{endpoint}"

        for attempt in range(self._max_retries + 1):
            try:
                response = await self._send_once(
                    "POST",
                    path,
                    api_key=api_key,
                    api_key_hash=api_key_hash,
                    lane="write",
                    json_body=payload,
                    idempotency_key=idempotency_key,
                    deadline_monotonic=deadline_monotonic,
                )
                body = response.json()
                shipment_data = body if isinstance(body, dict) else {}
                payment_link_raw = shipment_data.get("payment_link")
                payment_link = (
                    str(payment_link_raw) if isinstance(payment_link_raw, str) else None
                )
                shipment = _parse_shipment_state(shipment_data)
                return WriteResultDTO(
                    action_type=action_type,
                    idempotency_key=idempotency_key,
                    reconciled=False,
                    shipment=shipment,
                    payment_link=payment_link or shipment.payment_link,
                )
            except TmsRateLimitError:
                if attempt >= self._max_retries:
                    raise TmsOutcomeUncertainError(idempotency_key=idempotency_key) from None
                # Reconcile first is unnecessary for explicit 429 (rejected before processing),
                # and rate limiter pauses until Retry-After on the next attempt.
                continue
            except TmsRetryableError:
                # CRITICAL: reconcile BEFORE retrying so lost ACKs never duplicate writes.
                try:
                    shipment = await self.get_shipment(
                        api_key,
                        awb,
                        deadline_monotonic=deadline_monotonic,
                    )
                except TmsError:
                    raise TmsOutcomeUncertainError(idempotency_key=idempotency_key) from None

                if is_write_applied(action_type, payload, shipment):
                    return WriteResultDTO(
                        action_type=action_type,
                        idempotency_key=idempotency_key,
                        reconciled=True,
                        shipment=shipment,
                        payment_link=shipment.payment_link,
                    )

                if attempt >= self._max_retries:
                    raise TmsOutcomeUncertainError(idempotency_key=idempotency_key) from None

                delay = self._backoff_delay(attempt)
                if deadline_monotonic is not None and self._mono() + delay > deadline_monotonic:
                    raise TmsOutcomeUncertainError(idempotency_key=idempotency_key) from None
                await self._sleep(delay)

        raise TmsOutcomeUncertainError(idempotency_key=idempotency_key)
