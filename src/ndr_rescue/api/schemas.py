"""Strict Pydantic v2 request/response schemas (API_SPECIFICATION.md)."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class EvalStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    awb: str = Field(min_length=1, max_length=120)
    tms_api_key: str = Field(min_length=1, max_length=512)


class EvalMessageItem(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageItem]


class EvalMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)


class EvalMessageResponse(BaseModel):
    messages: list[EvalMessageItem]


class ChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    awb: str = Field(min_length=1, max_length=120)
    tms_api_key: str = Field(min_length=1, max_length=512)


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)


class OpsTakeoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool
    note: str | None = Field(default=None, max_length=500)
    expected_updated_at: datetime | None = None


class OpsManualMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
