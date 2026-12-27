"""Shared pytest fixtures (synthetic data only)."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.stubs.tms_stub import SyntheticTmsStub


class FakeClock:
    """Deterministic controllable UTC + monotonic clock for tests."""

    def __init__(self, start_utc: datetime | None = None, start_mono: float = 100.0) -> None:
        self._utc = start_utc or datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
        self._mono = start_mono

    def now_utc(self) -> datetime:
        return self._utc

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        from datetime import timedelta

        self._utc = self._utc + timedelta(seconds=seconds)
        self._mono += seconds


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def tms_stub() -> SyntheticTmsStub:
    return SyntheticTmsStub()
