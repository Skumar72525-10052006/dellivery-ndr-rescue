"""Application ports (Protocols) and DTOs separating use cases from adapters."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

ReasonCode = Literal[
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
]
LanguageCode = Literal["en", "hi", "hinglish", "ta"]
SlotCode = Literal["morning", "afternoon", "evening"]
WriteActionType = Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"]
RateLane = Literal["poll", "write", "read"]


@dataclass(frozen=True, slots=True)
class NdrCustomerDTO:
    name: str | None
    phone: str
    preferred_language: LanguageCode | None


@dataclass(frozen=True, slots=True)
class NdrAddressDTO:
    line1: str
    city: str
    pincode: str
    landmark: str | None = None


@dataclass(frozen=True, slots=True)
class NdrEventDTO:
    ndr_id: str
    awb: str
    brand: str
    reason_code: ReasonCode
    courier_remark: str | None
    attempt_no: int
    attempted_at: datetime
    payment_mode: str
    cod_amount_inr: Decimal
    customer: NdrCustomerDTO
    address: NdrAddressDTO
    status: str | None = None


@dataclass(frozen=True, slots=True)
class RawNdrRecordError:
    """Malformed TMS row quarantined without logging raw PII."""

    page_number: int
    error_reason: str
    raw_payload_json: str


@dataclass(frozen=True, slots=True)
class NdrPageDTO:
    events: tuple[NdrEventDTO, ...]
    dead_letters: tuple[RawNdrRecordError, ...]
    page: int
    per_page: int
    total: int
    next_page: int | None


@dataclass(frozen=True, slots=True)
class TimelineEntryDTO:
    at: str
    event: str
    detail: str


@dataclass(frozen=True, slots=True)
class ShipmentStateDTO:
    awb: str
    brand: str
    status: str
    payment_mode: str
    cod_amount_inr: Decimal
    address: dict[str, str | None]
    next_attempt: dict[str, str] | None
    payment_link: str | None
    opted_out: bool
    timeline: tuple[TimelineEntryDTO, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class PincodeCheckDTO:
    pincode: str
    valid: bool
    serviceable: bool

    @property
    def is_usable(self) -> bool:
        """TMS returns HTTP 200 for all inputs; BOTH flags must be True."""
        return self.valid and self.serviceable


@dataclass(frozen=True, slots=True)
class WriteResultDTO:
    action_type: WriteActionType
    idempotency_key: str
    reconciled: bool
    shipment: ShipmentStateDTO
    payment_link: str | None = None


@dataclass(frozen=True, slots=True)
class PollingCursorDTO:
    tms_api_key_hash: str
    tenant_scope: str
    next_page: int
    retry_after_until: datetime | None


class ClockPort(Protocol):
    def now_utc(self) -> datetime: ...
    def monotonic(self) -> float: ...


class RateLimiterPort(Protocol):
    async def acquire(
        self,
        api_key_hash: str,
        lane: RateLane,
        *,
        deadline_monotonic: float | None = None,
    ) -> None: ...

    async def mark_rate_limited(
        self,
        api_key_hash: str,
        retry_after_seconds: float,
    ) -> datetime: ...

    def paused_until_monotonic(self, api_key_hash: str) -> float: ...


class TmsGatewayPort(Protocol):
    async def list_open_ndrs(
        self,
        api_key: str,
        *,
        page: int = 1,
        per_page: int = 50,
        deadline_monotonic: float | None = None,
    ) -> NdrPageDTO: ...

    async def get_ndr_by_awb(
        self,
        api_key: str,
        awb: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> NdrEventDTO | None: ...

    async def get_shipment(
        self,
        api_key: str,
        awb: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> ShipmentStateDTO: ...

    async def check_pincode(
        self,
        api_key: str,
        pincode: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> PincodeCheckDTO: ...

    async def execute_write_with_reconcile(
        self,
        api_key: str,
        *,
        awb: str,
        action_type: WriteActionType,
        payload: dict[str, Any],
        idempotency_key: str,
        deadline_monotonic: float | None = None,
    ) -> WriteResultDTO: ...


class PollerRepoPort(Protocol):
    async def get_cursor(self, api_key_hash: str, tenant_scope: str) -> PollingCursorDTO: ...

    async def save_cursor(
        self,
        api_key_hash: str,
        tenant_scope: str,
        *,
        next_page: int,
        polled_at: datetime,
        retry_after_until: datetime | None = None,
        last_error: str | None = None,
    ) -> None: ...

    async def upsert_ndr_event(self, tenant_scope: str, event: NdrEventDTO) -> bool:
        """Persist event + shipment; return True if inserted, False if dup/stale."""
        ...

    async def quarantine_dead_letter(self, tenant_scope: str, error: RawNdrRecordError) -> None: ...
