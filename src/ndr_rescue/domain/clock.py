"""IST (Asia/Kolkata) clock and re-attempt delivery window rules (pure stdlib)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SlotLiteral = Literal["morning", "afternoon", "evening"]

# Same-day cutoff hour in IST: once hour >= cutoff, that slot has started/passed.
SLOT_CUTOFF_HOURS_IST: dict[SlotLiteral, int] = {
    "morning": 12,
    "afternoon": 16,
    "evening": 20,
}
ALL_SLOTS: tuple[SlotLiteral, ...] = ("morning", "afternoon", "evening")


class SystemIstClock:
    """Production clock using UTC internally and Asia/Kolkata for civil dates."""

    def now_utc(self) -> datetime:
        return datetime.now(UTC)

    def now_ist(self) -> datetime:
        return self.now_utc().astimezone(IST)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass
class FrozenClock:
    """Deterministic clock for unit tests and evals (never mutates wall time)."""

    current_utc: datetime
    current_mono: float = 100.0

    def __post_init__(self) -> None:
        if self.current_utc.tzinfo is None:
            self.current_utc = self.current_utc.replace(tzinfo=UTC)

    def now_utc(self) -> datetime:
        return self.current_utc

    def now_ist(self) -> datetime:
        return self.current_utc.astimezone(IST)

    def monotonic(self) -> float:
        return self.current_mono

    def advance(self, seconds: float) -> None:
        self.current_utc = self.current_utc + timedelta(seconds=seconds)
        self.current_mono += seconds


def valid_reattempt_dates(now_ist: datetime) -> tuple[date, ...]:
    """Return valid IST delivery dates in [today, today+3] excluding Sundays."""
    today = now_ist.astimezone(IST).date()
    return tuple(
        today + timedelta(days=offset)
        for offset in range(4)
        if (today + timedelta(days=offset)).weekday() != 6
    )


def available_slots_for_date(target_date: date, now_ist: datetime) -> tuple[SlotLiteral, ...]:
    """Return valid slots for target_date in IST, excluding Sundays and passed same-day slots."""
    local_now = now_ist.astimezone(IST)
    today = local_now.date()
    if target_date < today or target_date > today + timedelta(days=3):
        return ()
    if target_date.weekday() == 6:
        return ()
    if target_date > today:
        return ALL_SLOTS
    return tuple(slot for slot in ALL_SLOTS if local_now.hour < SLOT_CUTOFF_HOURS_IST[slot])


def is_valid_reattempt_slot(
    target_date: date,
    slot: SlotLiteral,
    now_ist: datetime,
) -> tuple[bool, str | None]:
    """Validate a (date, slot) pair strictly in IST.

    Returns (True, None) or (False, reason_code).
    """
    local_now = now_ist.astimezone(IST)
    today = local_now.date()
    if target_date.weekday() == 6:
        return (False, "sunday_not_allowed")
    if target_date < today or target_date > today + timedelta(days=3):
        return (False, "outside_3_day_window")
    allowed = available_slots_for_date(target_date, local_now)
    if slot not in allowed:
        return (False, "same_day_slot_passed")
    return (True, None)


def format_valid_window_summary(now_ist: datetime) -> str:
    """Short human-readable list of valid non-Sunday dates in [today, today+3] IST."""
    dates = valid_reattempt_dates(now_ist)
    return ", ".join(d.isoformat() for d in dates)
