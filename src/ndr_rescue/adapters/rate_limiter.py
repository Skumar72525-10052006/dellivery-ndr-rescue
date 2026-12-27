"""Per-API-key rate limiter (30 rpm total, <=15 rpm poll lane) + Retry-After parser."""
from __future__ import annotations

import asyncio
import hashlib
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from ndr_rescue.application.ports import RateLane
from ndr_rescue.domain.errors import TmsRateLimitError


def hash_api_key(api_key: str) -> str:
    """Return a non-reversible SHA-256 hex digest for keying rate limits and logs."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def parse_retry_after(header_value: str | None, *, now_utc: datetime | None = None) -> float:
    """Parse HTTP Retry-After header (numeric seconds or RFC 7231/9110 HTTP-date).

    Returns a non-negative wait duration in seconds (defaults to 2.0s if absent/invalid).
    """
    if not header_value:
        return 2.0
    raw = header_value.strip()
    if not raw:
        return 2.0
    try:
        seconds = float(raw)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        ref = now_utc or datetime.now(UTC)
        return max(0.0, (target - ref).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 2.0


@dataclass
class _KeyBucket:
    all_timestamps: deque[float] = field(default_factory=deque)
    poll_timestamps: deque[float] = field(default_factory=deque)
    paused_until_mono: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class InMemoryKeyRateLimiter:
    """Async per-sha256(tms_api_key) sliding-window limiter for --workers 1 deployments.

    Enforces:
    - Total cap per API key (default 30 requests / 60s window).
    - Separate poll lane cap (default 15 requests / 60s window) so writes and
      interactive pincode/?awb= lookups always have headroom.
    - Strict pause honoring server-provided Retry-After values.
    """

    def __init__(
        self,
        *,
        total_rpm: int = 30,
        poll_rpm: int = 15,
        window_seconds: float = 60.0,
        clock_mono: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if poll_rpm > total_rpm:
            raise ValueError("poll_rpm cannot exceed total_rpm")
        self._total_rpm = total_rpm
        self._poll_rpm = poll_rpm
        self._window = window_seconds
        self._mono = clock_mono or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._buckets: dict[str, _KeyBucket] = {}

    def _bucket(self, api_key_hash: str) -> _KeyBucket:
        bucket = self._buckets.get(api_key_hash)
        if bucket is None:
            bucket = _KeyBucket()
            self._buckets[api_key_hash] = bucket
        return bucket

    def _evict(self, bucket: _KeyBucket, now_mono: float) -> None:
        cutoff = now_mono - self._window
        while bucket.all_timestamps and bucket.all_timestamps[0] <= cutoff:
            bucket.all_timestamps.popleft()
        while bucket.poll_timestamps and bucket.poll_timestamps[0] <= cutoff:
            bucket.poll_timestamps.popleft()

    def paused_until_monotonic(self, api_key_hash: str) -> float:
        bucket = self._buckets.get(api_key_hash)
        return bucket.paused_until_mono if bucket is not None else 0.0

    async def mark_rate_limited(
        self,
        api_key_hash: str,
        retry_after_seconds: float,
    ) -> datetime:
        """Pause a single API key without affecting any other tenant/eval key."""
        wait = max(0.0, retry_after_seconds)
        now_mono = float(self._mono())
        bucket = self._bucket(api_key_hash)
        async with bucket.lock:
            target_mono = now_mono + wait
            if target_mono > bucket.paused_until_mono:
                bucket.paused_until_mono = target_mono
        return datetime.now(UTC) + timedelta(seconds=wait)

    async def acquire(
        self,
        api_key_hash: str,
        lane: RateLane,
        *,
        deadline_monotonic: float | None = None,
    ) -> None:
        """Reserve a slot in the per-key window, waiting if needed within deadline."""
        bucket = self._bucket(api_key_hash)
        while True:
            async with bucket.lock:
                now_mono = float(self._mono())
                self._evict(bucket, now_mono)

                wait_for = 0.0
                if bucket.paused_until_mono > now_mono:
                    wait_for = max(wait_for, bucket.paused_until_mono - now_mono)

                if len(bucket.all_timestamps) >= self._total_rpm:
                    wait_for = max(wait_for, (bucket.all_timestamps[0] + self._window) - now_mono)

                if lane == "poll" and len(bucket.poll_timestamps) >= self._poll_rpm:
                    wait_for = max(wait_for, (bucket.poll_timestamps[0] + self._window) - now_mono)

                if wait_for <= 0.0:
                    bucket.all_timestamps.append(now_mono)
                    if lane == "poll":
                        bucket.poll_timestamps.append(now_mono)
                    return

                if deadline_monotonic is not None and (now_mono + wait_for) > deadline_monotonic:
                    raise TmsRateLimitError(
                        retry_after_seconds=wait_for,
                        message="Rate-limit wait exceeds remaining caller time budget.",
                    )

            await self._sleep(wait_for)
