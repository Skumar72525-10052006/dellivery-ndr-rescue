"""Customer WhatsApp-style web chat endpoints (/api/chat/*) using hashed session tokens."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request

from ndr_rescue.adapters.postgres_repos import PostgresWorkflowRepo
from ndr_rescue.api.schemas import ChatMessageRequest, ChatSessionRequest
from ndr_rescue.application.orchestrator import ConversationOrchestrator
from ndr_rescue.domain.errors import AppError

router = APIRouter(prefix="/api/chat", tags=["chat"])


def _extract_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError("unauthorized", "Session Bearer token required.", http_status=401)
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise AppError("unauthorized", "Session Bearer token required.", http_status=401)
    return token


@router.post("/sessions")
async def chat_start_session(
    body: ChatSessionRequest,
    request: Request,
) -> dict[str, Any]:
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    res = await orchestrator.start_conversation(
        awb=body.awb.strip(),
        tms_api_key=body.tms_api_key.strip(),
        is_eval=False,
        issue_session_token=True,
    )
    return res


@router.get("/sessions/{conversation_id}/messages")
async def chat_get_messages(
    conversation_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    token = _extract_bearer(authorization)
    repo: PostgresWorkflowRepo = request.app.state.repo
    msgs = await repo.get_chat_messages(conversation_id, token)
    return {"messages": msgs}


@router.post("/sessions/{conversation_id}/messages")
async def chat_send_message(
    conversation_id: str,
    body: ChatMessageRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> dict[str, Any]:
    token = _extract_bearer(authorization)
    repo: PostgresWorkflowRepo = request.app.state.repo
    await repo.verify_chat_session(conversation_id, token)
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    return await orchestrator.handle_message(
        conversation_id=conversation_id,
        raw_text=body.text,
        request_id=x_request_id.strip() if x_request_id and x_request_id.strip() else None,
    )
