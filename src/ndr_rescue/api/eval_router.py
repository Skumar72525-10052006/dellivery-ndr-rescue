"""Immutable evaluation hook endpoints (/api/eval/*), gated by EVAL_HOOKS_ENABLED."""
from __future__ import annotations

from fastapi import APIRouter, Header, Request

from ndr_rescue.api.schemas import (
    EvalMessageItem,
    EvalMessageRequest,
    EvalMessageResponse,
    EvalStartRequest,
    EvalStartResponse,
)
from ndr_rescue.application.orchestrator import ConversationOrchestrator
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.errors import AppError

router = APIRouter(prefix="/api/eval", tags=["eval"])


def _require_eval_enabled(request: Request) -> tuple[Settings, ConversationOrchestrator]:
    settings: Settings = request.app.state.settings
    if not settings.eval_hooks_enabled:
        # Must return 404 (not 401/403) when disabled!
        raise AppError("eval_disabled", "Not found.", http_status=404)
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    return (settings, orchestrator)


@router.post("/conversations", response_model=EvalStartResponse)
async def eval_start_conversation(
    body: EvalStartRequest,
    request: Request,
) -> EvalStartResponse:
    _, orchestrator = _require_eval_enabled(request)
    res = await orchestrator.start_conversation(
        awb=body.awb.strip(),
        tms_api_key=body.tms_api_key.strip(),
        is_eval=True,
    )
    return EvalStartResponse(
        conversation_id=str(res["conversation_id"]),
        messages=[EvalMessageItem(text=str(m["text"])) for m in res["messages"]],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=EvalMessageResponse)
async def eval_send_message(
    conversation_id: str,
    body: EvalMessageRequest,
    request: Request,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> EvalMessageResponse:
    _, orchestrator = _require_eval_enabled(request)
    res = await orchestrator.handle_message(
        conversation_id=conversation_id,
        raw_text=body.text,
        request_id=x_request_id.strip() if x_request_id and x_request_id.strip() else None,
    )
    return EvalMessageResponse(
        messages=[EvalMessageItem(text=str(m["text"])) for m in res["messages"]],
    )
