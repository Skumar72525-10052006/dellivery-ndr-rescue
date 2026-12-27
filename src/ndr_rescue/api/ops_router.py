"""Ops console endpoints (/api/ops/*) protected by Bearer OPS_ADMIN_TOKEN."""
from __future__ import annotations

import hmac
import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status

from ndr_rescue.adapters.postgres_repos import PostgresWorkflowRepo
from ndr_rescue.api.schemas import OpsManualMessageRequest, OpsTakeoverRequest
from ndr_rescue.application.metrics import get_ops_metrics
from ndr_rescue.config.brand_loader import load_brand_configs
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.errors import AppError

LOCKED_SAFETY_INVARIANTS: tuple[str, ...] = (
    "opt_out_global_live_suppression",
    "takeover_active_blocks_bot_and_writes",
    "no_promise_approved_templates_only",
    "zero_customer_free_text_to_cloud_llm",
    "sunday_and_3day_ist_window",
    "city_and_pincode_serviceability_required",
    "explicit_confirmation_before_write",
    "pii_encryption_and_log_redaction",
)

_EVAL_REPORT_PATHS: tuple[Path, ...] = (
    Path(__file__).resolve().parents[3] / "evals" / "reports" / "g1_eval_report.json",
    Path.cwd() / "evals" / "reports" / "g1_eval_report.json",
    Path(__file__).resolve().parents[1] / "config" / "g1_eval_summary.json",
)

router = APIRouter(prefix="/api/ops", tags=["ops"])


def require_ops_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    settings: Settings = request.app.state.settings
    expected = settings.ops_admin_token.strip()
    if not expected or not authorization or not authorization.startswith("Bearer "):
        raise AppError("unauthorized", "Valid Bearer token required.", http_status=401)
    supplied = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied, expected):
        raise AppError("unauthorized", "Invalid Bearer token.", http_status=401)


@router.get("/conversations", dependencies=[Depends(require_ops_auth)])
async def ops_list_conversations(
    request: Request,
    conv_status: str | None = Query(default=None, alias="status"),
    reason_code: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    language: str | None = Query(default=None),
    escalated: bool | None = Query(default=None),
    takeover_active: bool | None = Query(default=None),
    include_eval: bool = Query(default=False),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    repo: PostgresWorkflowRepo = request.app.state.repo
    data, next_cursor = await repo.list_ops_conversations(
        status=conv_status,
        reason_code=reason_code,
        brand=brand,
        language=language,
        escalated=escalated,
        takeover_active=takeover_active,
        include_eval=include_eval,
        cursor=cursor,
        limit=limit,
    )
    return {"data": data, "next_cursor": next_cursor}


@router.get("/conversations/{conversation_id}", dependencies=[Depends(require_ops_auth)])
async def ops_get_conversation(
    conversation_id: str,
    request: Request,
) -> dict[str, Any]:
    repo: PostgresWorkflowRepo = request.app.state.repo
    detail = await repo.get_ops_conversation_detail(conversation_id)
    if detail is None:
        raise AppError("not_found", "Conversation not found.", http_status=404)
    return detail


@router.post("/conversations/{conversation_id}/takeover", dependencies=[Depends(require_ops_auth)])
async def ops_set_takeover(
    conversation_id: str,
    body: OpsTakeoverRequest,
    request: Request,
) -> dict[str, Any]:
    repo: PostgresWorkflowRepo = request.app.state.repo
    return await repo.set_takeover(
        conversation_id,
        active=body.active,
        note=body.note,
        expected_updated_at=body.expected_updated_at,
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_ops_auth)],
)
async def ops_send_manual_message(
    conversation_id: str,
    body: OpsManualMessageRequest,
    request: Request,
) -> dict[str, Any]:
    repo: PostgresWorkflowRepo = request.app.state.repo
    return await repo.send_ops_manual_message(conversation_id, body.text)


@router.get("/metrics", dependencies=[Depends(require_ops_auth)])
async def ops_get_metrics(
    request: Request,
    include_eval: bool = Query(default=False),
    brand: str | None = Query(default=None),
    from_ts: Annotated[datetime | None, Query(alias="from")] = None,
    to_ts: Annotated[datetime | None, Query(alias="to")] = None,
) -> dict[str, Any]:
    repo: PostgresWorkflowRepo = request.app.state.repo
    return await get_ops_metrics(
        repo,
        include_eval=include_eval,
        brand=brand,
        from_ts=from_ts,
        to_ts=to_ts,
    )


@router.get("/brands", dependencies=[Depends(require_ops_auth)])
async def ops_get_brands() -> dict[str, Any]:
    """Return validated G2 brand configs plus read-only safety invariants."""
    registry = load_brand_configs()
    return {
        "brands": [
            {
                "brand_id": cfg.brand_id,
                "display_name": cfg.display_name,
                "tone": cfg.tone,
                "allowed_actions": list(cfg.allowed_actions),
                "languages": list(cfg.languages),
                "reminder_hours": cfg.reminder_hours,
            }
            for cfg in registry.values()
        ],
        "locked_safety_invariants": list(LOCKED_SAFETY_INVARIANTS),
    }


@router.get("/eval-summary", dependencies=[Depends(require_ops_auth)])
async def ops_get_eval_summary() -> dict[str, Any]:
    """Return redacted aggregate G1 evaluation summary when present locally."""
    for candidate in _EVAL_REPORT_PATHS:
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {"available": True, "report": data}
            except (OSError, ValueError):
                break
    return {"available": False, "report": None}
