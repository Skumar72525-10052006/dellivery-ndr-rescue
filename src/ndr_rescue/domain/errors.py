"""Domain error hierarchy (pure stdlib, stable error codes)."""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base error carrying a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
        http_status: int = 500,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = details or {}
        self.retryable = retryable
        self.http_status = http_status


class TmsError(AppError):
    """Base error for upstream Dellivery TMS failures."""


class TmsRetryableError(TmsError):
    """Transient TMS error (408, 5xx, timeout, or transport reset)."""

    def __init__(
        self,
        code: str = "upstream_tms_unavailable",
        message: str = "Upstream TMS temporarily unavailable.",
        *,
        http_status: int = 502,
        last_status: int | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if last_status is not None:
            details["tms_status"] = last_status
        super().__init__(
            code,
            message,
            details=details,
            retryable=True,
            http_status=http_status,
        )
        self.last_status = last_status


class TmsRateLimitError(TmsRetryableError):
    """Raised when TMS returns 429 or the local per-key budget cannot wait."""

    def __init__(
        self,
        retry_after_seconds: float,
        message: str = "TMS rate limit exceeded.",
    ) -> None:
        super().__init__(
            code="rate_limit_exceeded",
            message=message,
            http_status=429,
            last_status=429,
        )
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        self.details["retry_after_seconds"] = round(self.retry_after_seconds, 2)


class TmsCircuitOpenError(TmsRetryableError):
    """Raised when the per-key circuit breaker is open after repeated failures."""

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__(
            code="upstream_tms_circuit_open",
            message="TMS circuit breaker is temporarily open.",
            http_status=503,
        )
        self.retry_after_seconds = max(0.0, retry_after_seconds)


class TmsTerminalError(TmsError):
    """Non-retryable 4xx TMS response (400, 401, 403, 404, 409, 422)."""

    def __init__(
        self,
        tms_code: str,
        message: str,
        *,
        tms_status: int,
        http_status: int = 502,
    ) -> None:
        super().__init__(
            code=tms_code,
            message=message,
            details={"tms_status": tms_status, "tms_code": tms_code},
            retryable=False,
            http_status=http_status,
        )
        self.tms_status = tms_status
        self.tms_code = tms_code


class TmsOptedOutError(TmsTerminalError):
    """Raised when TMS returns 409 OPTED_OUT for a shipment."""

    def __init__(self, message: str = "Customer opted out on TMS.") -> None:
        super().__init__(
            tms_code="OPTED_OUT",
            message=message,
            tms_status=409,
            http_status=409,
        )


class TmsValidationError(TmsTerminalError):
    """Raised when TMS rejects payload (e.g. 422 SUNDAY or 422 BAD_PINCODE)."""

    def __init__(self, tms_code: str, message: str) -> None:
        super().__init__(
            tms_code=tms_code,
            message=message,
            tms_status=422,
            http_status=422,
        )


class TmsAuthError(TmsTerminalError):
    """Raised when TMS rejects credentials with 401 or 403."""

    def __init__(self, tms_status: int = 401) -> None:
        super().__init__(
            tms_code="TMS_UNAUTHORIZED",
            message="TMS rejected the tenant API key.",
            tms_status=tms_status,
            http_status=401,
        )


class TmsOutcomeUncertainError(TmsRetryableError):
    """Raised when a write timed out/5xx and reconciliation could not confirm outcome."""

    def __init__(
        self,
        idempotency_key: str,
        message: str = "Write outcome could not be confirmed within the turn budget.",
    ) -> None:
        super().__init__(
            code="write_outcome_uncertain",
            message=message,
            http_status=503,
        )
        self.idempotency_key = idempotency_key
