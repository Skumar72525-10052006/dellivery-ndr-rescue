"""Protected internal cron tick endpoint (/internal/tick)."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, Request

from ndr_rescue.adapters.postgres_repos import PostgresPollerRepo, PostgresWorkflowRepo
from ndr_rescue.application.ports import ClockPort, TmsGatewayPort
from ndr_rescue.application.reminders import run_internal_tick
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.errors import AppError

router = APIRouter(prefix="/internal", tags=["internal"])


def require_tick_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    settings: Settings = request.app.state.settings
    expected = settings.internal_tick_secret.strip()
    if not expected or not authorization or not authorization.startswith("Bearer "):
        raise AppError("unauthorized", "Valid internal tick secret required.", http_status=401)
    supplied = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied, expected):
        raise AppError("unauthorized", "Invalid internal tick secret.", http_status=401)


@router.post("/tick", dependencies=[Depends(require_tick_auth)])
async def internal_tick(request: Request) -> dict[str, int]:
    settings: Settings = request.app.state.settings
    repo: PostgresWorkflowRepo = request.app.state.repo
    poller_repo: PostgresPollerRepo = request.app.state.poller_repo
    tms: TmsGatewayPort = request.app.state.tms
    clock: ClockPort = request.app.state.clock
    return await run_internal_tick(
        repo=repo,
        poller_repo=poller_repo,
        tms=tms,
        clock=clock,
        live_tms_api_key=settings.tms_live_api_key.strip(),
    )
