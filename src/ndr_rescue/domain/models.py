"""Pure domain value objects, Unicode normalizers, and typed outcome schemas."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from ndr_rescue.domain.clock import SlotLiteral

LanguageCode = Literal["en", "hi", "hinglish", "ta"]
ReasonCode = Literal[
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
]
OutcomeType = Literal["reattempt", "address_update", "prepaid", "rto"]
ConversationState = Literal[
    "NEW",
    "OPEN",
    "AWAITING_CONFIRMATION",
    "PENDING_WRITE",
    "RESOLVED",
    "RTO_CONFIRMED",
    "CLOSED_ABUSE",
    "OPTED_OUT",
    "ESCALATED_TO_OPS",
]
BrandTone = Literal["warm_concise", "neutral_direct"]

# Devanagari digits (U+0966..U+096F) and Tamil digits (U+0BE6..U+0BEF) -> ASCII 0..9.
# Using exact code-point mapping preserves all Indic matras, nukta, halant, and pulli!
_DIGIT_TRANSLATION: dict[int, str] = {
    **{0x0966 + i: str(i) for i in range(10)},
    **{0x0BE6 + i: str(i) for i in range(10)},
}

_PINCODE_RE = re.compile(r"^[1-9][0-9]{5}$")
_NON_DIGIT_RE = re.compile(r"[^0-9]+")


def normalize_nfc(text: str) -> str:
    """Apply Unicode NFC normalization without stripping Indic combining marks."""
    return unicodedata.normalize("NFC", text)


def fold_unicode_digits(text: str) -> str:
    """Convert Devanagari and Tamil digits to ASCII 0-9 for parsing/redaction copies."""
    return normalize_nfc(text).translate(_DIGIT_TRANSLATION)


@dataclass(frozen=True, slots=True)
class IndianPhone:
    """Validated 10-digit Indian mobile value object.

    Rules (AGENTS.md / NFR-06):
    - Fold Devanagari/Tamil digits first.
    - Strip leading '91' ONLY from 12-digit numbers (10-digit mobiles start with 91!).
    - Strip leading '0' ONLY from 11-digit numbers.
    - Reject anything else instead of truncating or guessing.
    """

    digits_10: str

    @classmethod
    def parse(cls, raw: str) -> IndianPhone:
        folded = fold_unicode_digits(raw)
        digits = _NON_DIGIT_RE.sub("", folded)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) != 10:
            raise ValueError(f"invalid_indian_phone_length:{len(digits)}")
        if digits[0] not in "6789":
            raise ValueError("invalid_indian_phone_prefix")
        return cls(digits_10=digits)

    @property
    def e164(self) -> str:
        return f"+91{self.digits_10}"

    @property
    def last4(self) -> str:
        return self.digits_10[-4:]

    @property
    def masked(self) -> str:
        return f"XXXXXX{self.last4}"


@dataclass(frozen=True, slots=True)
class Pincode:
    """Strict 6-digit Indian pincode value object (ASCII after Unicode digit folding)."""

    value: str

    @classmethod
    def parse(cls, raw: str) -> Pincode:
        cleaned = fold_unicode_digits(raw).strip()
        if not _PINCODE_RE.match(cleaned):
            raise ValueError("invalid_pincode_format")
        return cls(value=cleaned)


@dataclass(frozen=True, slots=True)
class ReattemptExtraction:
    requested_date: date | None = None
    slot: SlotLiteral | None = None


@dataclass(frozen=True, slots=True)
class AddressExtraction:
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    pincode_source: Literal["customer_supplied", "existing_shipment"] | None = None
    invalid_pincode_candidate: str | None = None


@dataclass(frozen=True, slots=True)
class PrepaidExtraction:
    switch_to_prepaid: bool = False


@dataclass(frozen=True, slots=True)
class RtoExtraction:
    confirm_rto: bool = False
    reason_code: Literal["no_longer_needed", "not_ordered", "refused", "other"] | None = None


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    outcome_type: OutcomeType
    payload: dict[str, Any]
    expires_at_ist: datetime | None = None


@dataclass(frozen=True, slots=True)
class ConfirmedOutcome:
    """Type-level proof that customer explicitly confirmed before TMS write-back."""

    outcome_type: OutcomeType
    payload: dict[str, Any]
    confirmed_action_seq: int
    confirmed_by_customer: Literal[True] = True


_ALLOWED_BRAND_KEYS: frozenset[str] = frozenset(
    {
        "brand_id",
        "display_name",
        "tone",
        "allowed_actions",
        "languages",
        "reminder_hours",
    }
)
_VALID_ACTIONS: frozenset[str] = frozenset({"reattempt", "address_update", "prepaid", "rto"})
_VALID_LANGS: frozenset[str] = frozenset({"en", "hi", "hinglish", "ta"})
_VALID_TONES: frozenset[str] = frozenset({"warm_concise", "neutral_direct"})


@dataclass(frozen=True, slots=True)
class BrandConfig:
    """G2 per-brand configuration (physically cannot override safety invariants)."""

    brand_id: str
    display_name: str
    tone: BrandTone = "warm_concise"
    allowed_actions: tuple[OutcomeType, ...] = field(
        default=("reattempt", "address_update", "prepaid", "rto")
    )
    languages: tuple[LanguageCode, ...] = field(default=("en", "hi", "hinglish", "ta"))
    reminder_hours: int = 2

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BrandConfig:
        unknown_keys = set(raw.keys()) - _ALLOWED_BRAND_KEYS
        if unknown_keys:
            raise ValueError(f"forbidden_brand_config_keys:{sorted(unknown_keys)}")

        brand_id = str(raw.get("brand_id", "")).strip().lower()
        display_name = str(raw.get("display_name", "")).strip()
        if not brand_id or not display_name:
            raise ValueError("brand_id_and_display_name_required")

        tone_raw = str(raw.get("tone", "warm_concise")).strip()
        if tone_raw not in _VALID_TONES:
            raise ValueError(f"invalid_brand_tone:{tone_raw}")
        tone: BrandTone = "neutral_direct" if tone_raw == "neutral_direct" else "warm_concise"

        actions_raw = raw.get("allowed_actions", ["reattempt", "address_update", "prepaid", "rto"])
        if not isinstance(actions_raw, list) or not actions_raw:
            raise ValueError("allowed_actions_must_be_non_empty_list")
        actions: list[OutcomeType] = []
        for item in actions_raw:
            if item not in _VALID_ACTIONS:
                raise ValueError(f"invalid_brand_action:{item}")
            if item == "reattempt":
                actions.append("reattempt")
            elif item == "address_update":
                actions.append("address_update")
            elif item == "prepaid":
                actions.append("prepaid")
            else:
                actions.append("rto")

        langs_raw = raw.get("languages", ["en", "hi", "hinglish", "ta"])
        if not isinstance(langs_raw, list) or not langs_raw:
            raise ValueError("languages_must_be_non_empty_list")
        langs: list[LanguageCode] = []
        for item in langs_raw:
            if item not in _VALID_LANGS:
                raise ValueError(f"invalid_brand_language:{item}")
            if item == "en":
                langs.append("en")
            elif item == "hi":
                langs.append("hi")
            elif item == "hinglish":
                langs.append("hinglish")
            else:
                langs.append("ta")

        reminder_hours = raw.get("reminder_hours", 2)
        if not isinstance(reminder_hours, int) or isinstance(reminder_hours, bool):
            raise ValueError("invalid_reminder_hours")
        if not (1 <= reminder_hours <= 24):
            raise ValueError("reminder_hours_out_of_range")

        return cls(
            brand_id=brand_id,
            display_name=display_name,
            tone=tone,
            allowed_actions=tuple(actions),
            languages=tuple(langs),
            reminder_hours=reminder_hours,
        )
