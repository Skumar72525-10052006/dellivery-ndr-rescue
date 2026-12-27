"""Ops KPI metrics service with bounded date ranges and zero-rescue null safety."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ndr_rescue.adapters.postgres_repos import PostgresWorkflowRepo
from ndr_rescue.domain.errors import AppError

MAX_RANGE_DAYS = 90
DEFAULT_RANGE_DAYS = 30


async def get_ops_metrics(
    repo: PostgresWorkflowRepo,
    *,
    include_eval: bool = False,
    brand: str | None = None,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
) -> dict[str, Any]:
    """Compute honest pilot KPIs over a bounded window (max 90 days)."""
    end_ts = to_ts.astimezone(UTC) if to_ts else (datetime.now(UTC) + timedelta(minutes=1))
    start_ts = from_ts.astimezone(UTC) if from_ts else (end_ts - timedelta(days=DEFAULT_RANGE_DAYS))
    if start_ts >= end_ts:
        raise AppError("invalid_request", "'from' must be earlier than 'to'.", http_status=422)
    if (end_ts - start_ts) > timedelta(days=MAX_RANGE_DAYS):
        raise AppError(
            "invalid_request",
            f"Date range cannot exceed {MAX_RANGE_DAYS} days.",
            http_status=422,
        )
    brand_filter = brand.strip().lower() if brand and brand.strip() else None
    return await repo.compute_metrics(
        is_eval=None if include_eval else False,
        brand_id=brand_filter,
        from_ts=start_ts,
        to_ts=end_ts,
    )
