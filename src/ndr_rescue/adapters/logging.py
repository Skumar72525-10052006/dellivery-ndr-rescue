"""Structured JSON logger with strict allowlist and Unicode-aware PII/secret redaction."""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from ndr_rescue.domain.models import fold_unicode_digits

ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "request_id",
        "conversation_id",
        "awb",
        "event_type",
        "status_code",
        "latency_ms",
        "intent_id",
        "language",
        "error_code",
        "attempt",
        "page",
    }
)

_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-~+/=]{8,}")
_API_KEY_RE = re.compile(r"(?i)(?:tms_api_key|api[_-]?key|secret|token)\s*[:=]\s*['\"]?[^\s,'\"]+")
_RAW_TMS_KEY_RE = re.compile(r"\btms_[A-Za-z0-9_-]{8,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")
_LONG_DIGIT_RE = re.compile(r"(?<!\d)\d{10,12}(?!\d)")
_SPOKEN_DIGITS_RE = re.compile(
    r"(?i)\b(?:(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b[\s,\-]*){6,}"
)
_PINCODE_RE = re.compile(r"(?<![A-Za-z0-9])[1-9]\d{5}(?![A-Za-z0-9])")


def redact_text(value: str) -> str:
    """Scrub secrets, Indian mobiles (incl. Devanagari/Tamil digits), and spoken digits."""
    folded = fold_unicode_digits(value)
    scrubbed = _BEARER_RE.sub("Bearer [REDACTED]", folded)
    scrubbed = _API_KEY_RE.sub("[REDACTED_SECRET]", scrubbed)
    scrubbed = _RAW_TMS_KEY_RE.sub("[REDACTED_SECRET]", scrubbed)
    scrubbed = _PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
    scrubbed = _LONG_DIGIT_RE.sub("[REDACTED_DIGITS]", scrubbed)
    scrubbed = _SPOKEN_DIGITS_RE.sub("[REDACTED_SPOKEN_DIGITS]", scrubbed)
    scrubbed = _PINCODE_RE.sub("[REDACTED_PIN]", scrubbed)
    return scrubbed


def build_log_record(level: str, event_type: str, **fields: Any) -> str:
    """Build a single-line JSON log record keeping only allowlisted safe fields."""
    payload: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": level.upper(),
        "event_type": redact_text(event_type),
    }
    for key, val in fields.items():
        if key not in ALLOWED_LOG_FIELDS or val is None:
            continue
        if isinstance(val, str):
            payload[key] = redact_text(val)
        elif isinstance(val, (int, float, bool)):
            payload[key] = val
        else:
            payload[key] = redact_text(str(val))
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class RedactedJsonLogger:
    """Thin wrapper over stdlib logging emitting redacted allowlisted JSON only."""

    def __init__(self, name: str = "ndr_rescue") -> None:
        self._logger = logging.getLogger(name)

    def info(self, event_type: str, **fields: Any) -> None:
        self._logger.info(build_log_record("INFO", event_type, **fields))

    def warning(self, event_type: str, **fields: Any) -> None:
        self._logger.warning(build_log_record("WARNING", event_type, **fields))

    def error(self, event_type: str, **fields: Any) -> None:
        self._logger.error(build_log_record("ERROR", event_type, **fields))
