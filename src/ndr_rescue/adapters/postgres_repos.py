"""PostgreSQL 16 async repositories (parameterized SQL, short tx, fencing-token safe)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import CursorResult, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ndr_rescue.adapters.crypto import FieldCipher
from ndr_rescue.adapters.db import short_tx
from ndr_rescue.adapters.rate_limiter import hash_api_key
from ndr_rescue.application.ports import (
    NdrEventDTO,
    PollingCursorDTO,
    RawNdrRecordError,
)
from ndr_rescue.domain.errors import AppError
from ndr_rescue.domain.models import (
    ConversationState,
    LanguageCode,
    OutcomeType,
    PendingConfirmation,
    ReasonCode,
)
from ndr_rescue.domain.templates import render_template


def compute_idempotency_key(
    conversation_id: str,
    action_seq: int,
    action_type: str,
    payload: dict[str, Any],
) -> str:
    """Build deterministic durable Idempotency-Key including confirmed_action_seq (TMS-Q1)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    material = f"{conversation_id}:{action_seq}:{action_type}:{canonical}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _rowcount(res: Any) -> int:
    return int(cast(CursorResult[Any], res).rowcount or 0)


def opt_out_scope_for(tenant_scope: str, *, is_eval: bool) -> str:
    """Live suppression is global ('live'); eval suppression stays isolated per tenant."""
    return tenant_scope if is_eval else "live"


@dataclass(frozen=True, slots=True)
class ClaimedConversation:
    conversation_id: str
    tenant_scope: str
    awb: str
    is_eval: bool
    brand_id: str
    reason_code: ReasonCode
    cod_amount_inr: Decimal
    shipment_city: str
    shipment_pincode: str
    phone_hash: str
    tms_opted_out: bool
    tms_api_key: str
    tms_api_key_hash: str
    state: ConversationState
    language: LanguageCode
    takeover_active: bool
    confirmed_action_seq: int
    pending_confirmation: PendingConfirmation | None
    fencing_token: int
    opted_out: bool
    has_unresolved_write: bool
    session_token_hash: str | None
    clarify_count: int = 0


@dataclass(frozen=True, slots=True)
class InboundClaimResult:
    outcome: str  # "claimed", "replay", "in_progress"
    response_json: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class UnresolvedWriteRow:
    write_id: int
    tenant_scope: str
    awb: str
    conversation_id: str
    action_seq: int
    action_type: str
    idempotency_key: str
    payload: dict[str, Any]
    tms_api_key: str
    attempt_count: int
    created_at: datetime
    language: LanguageCode
    brand_id: str
    cod_amount_inr: Decimal


class PostgresPollerRepo:
    """Implements PollerRepoPort against PostgreSQL 16."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: FieldCipher,
    ) -> None:
        self._sf = session_factory
        self._cipher = cipher

    async def get_cursor(self, api_key_hash: str, tenant_scope: str) -> PollingCursorDTO:
        async with short_tx(self._sf) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT next_page, retry_after_until FROM polling_state "
                        "WHERE tms_api_key_hash = :kh"
                    ),
                    {"kh": api_key_hash},
                )
            ).first()
        if row is None:
            return PollingCursorDTO(
                tms_api_key_hash=api_key_hash,
                tenant_scope=tenant_scope,
                next_page=1,
                retry_after_until=None,
            )
        return PollingCursorDTO(
            tms_api_key_hash=api_key_hash,
            tenant_scope=tenant_scope,
            next_page=int(row[0]),
            retry_after_until=row[1],
        )

    async def save_cursor(
        self,
        api_key_hash: str,
        tenant_scope: str,
        *,
        next_page: int,
        polled_at: datetime,
        retry_after_until: datetime | None = None,
        last_error: str | None = None,
    ) -> None:
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO polling_state (
                        tms_api_key_hash, tenant_scope, next_page,
                        retry_after_until, last_polled_at, last_error
                    ) VALUES (:kh, :scope, :np, :rau, :pat, :err)
                    ON CONFLICT (tms_api_key_hash) DO UPDATE SET
                        tenant_scope = EXCLUDED.tenant_scope,
                        next_page = EXCLUDED.next_page,
                        retry_after_until = EXCLUDED.retry_after_until,
                        last_polled_at = EXCLUDED.last_polled_at,
                        last_error = EXCLUDED.last_error
                    """
                ),
                {
                    "kh": api_key_hash,
                    "scope": tenant_scope,
                    "np": max(1, next_page),
                    "rau": retry_after_until,
                    "pat": polled_at,
                    "err": last_error,
                },
            )

    async def upsert_ndr_event(self, tenant_scope: str, event: NdrEventDTO) -> bool:
        phone_hash = self._cipher.hash_phone_safe(event.customer.phone)
        phone_last4 = self._cipher.phone_last4(event.customer.phone)
        brand_id = event.brand.strip().lower().replace(" ", "_") or "default"
        pin = event.address.pincode if len(event.address.pincode) == 6 else "000000"
        async with short_tx(self._sf) as session:
            # Skip stale lower attempt_no without overwriting latest_attempt_no.
            existing = (
                await session.execute(
                    text(
                        "SELECT latest_attempt_no FROM shipments "
                        "WHERE tenant_scope = :scope AND awb = :awb"
                    ),
                    {"scope": tenant_scope, "awb": event.awb},
                )
            ).first()
            if existing is not None and event.attempt_no < int(existing[0]):
                return False

            await session.execute(
                text(
                    """
                    INSERT INTO shipments (
                        tenant_scope, awb, brand_id, tms_status, payment_mode,
                        cod_amount_inr, city, pincode, latest_attempt_no,
                        address_enc, customer_name_enc, phone_enc,
                        phone_last4, phone_hash, synced_at
                    ) VALUES (
                        :scope, :awb, :brand, :status, :pmode,
                        :cod, :city, :pin, :att,
                        :addr_enc, :name_enc, :phone_enc,
                        :last4, :phash, now()
                    )
                    ON CONFLICT (tenant_scope, awb) DO UPDATE SET
                        tms_status = EXCLUDED.tms_status,
                        payment_mode = EXCLUDED.payment_mode,
                        cod_amount_inr = EXCLUDED.cod_amount_inr,
                        city = EXCLUDED.city,
                        pincode = EXCLUDED.pincode,
                        latest_attempt_no = GREATEST(
                            shipments.latest_attempt_no, EXCLUDED.latest_attempt_no
                        ),
                        synced_at = now()
                    """
                ),
                {
                    "scope": tenant_scope,
                    "awb": event.awb,
                    "brand": brand_id,
                    "status": event.status or "NDR",
                    "pmode": event.payment_mode,
                    "cod": event.cod_amount_inr,
                    "city": event.address.city,
                    "pin": pin,
                    "att": event.attempt_no,
                    "addr_enc": self._cipher.encrypt_text(event.address.line1),
                    "name_enc": self._cipher.encrypt_optional(event.customer.name),
                    "phone_enc": self._cipher.encrypt_text(event.customer.phone),
                    "last4": phone_last4,
                    "phash": phone_hash,
                },
            )
            res = await session.execute(
                text(
                    """
                    INSERT INTO ndr_events (
                        tenant_scope, ndr_id, awb, attempt_no, reason_code,
                        courier_remark_enc, preferred_language, attempted_at
                    ) VALUES (
                        :scope, :nid, :awb, :att, :reason,
                        :rem_enc, :lang, :at
                    )
                    ON CONFLICT (tenant_scope, ndr_id, attempt_no) DO NOTHING
                    """
                ),
                {
                    "scope": tenant_scope,
                    "nid": event.ndr_id,
                    "awb": event.awb,
                    "att": event.attempt_no,
                    "reason": event.reason_code,
                    "rem_enc": self._cipher.encrypt_optional(event.courier_remark),
                    "lang": event.customer.preferred_language,
                    "at": event.attempted_at,
                },
            )
            return _rowcount(res) > 0

    async def quarantine_dead_letter(self, tenant_scope: str, error: RawNdrRecordError) -> None:
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO ndr_poll_dead_letter (
                        tenant_scope, page_number, error_reason, raw_payload_enc
                    ) VALUES (:scope, :page, :reason, :raw_enc)
                    """
                ),
                {
                    "scope": tenant_scope,
                    "page": error.page_number,
                    "reason": error.error_reason,
                    "raw_enc": self._cipher.encrypt_text(error.raw_payload_json),
                },
            )


class PostgresWorkflowRepo:
    """Core repository for conversations, leases, writes, opt-out, timeline, ops, and KPIs."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: FieldCipher,
    ) -> None:
        self._sf = session_factory
        self._cipher = cipher

    async def upsert_shipment_and_ndr(
        self,
        tenant_scope: str,
        event: NdrEventDTO,
    ) -> tuple[str, str | None]:
        """Upsert shipment + NDR event; returns (phone_hash, phone_last4)."""
        poller_repo = PostgresPollerRepo(self._sf, self._cipher)
        await poller_repo.upsert_ndr_event(tenant_scope, event)
        return (
            self._cipher.hash_phone_safe(event.customer.phone),
            self._cipher.phone_last4(event.customer.phone),
        )

    async def create_or_get_active_conversation(
        self,
        *,
        conversation_id: str,
        tenant_scope: str,
        awb: str,
        is_eval: bool,
        reason_code: ReasonCode,
        tms_api_key: str,
        language: LanguageCode,
        opener_template_key: str,
        opener_text: str,
        reminder_hours: int,
        session_token_hash: str | None = None,
        now_utc: datetime | None = None,
    ) -> tuple[str, list[str], bool]:
        """Create conversation + opener + timeline atomically, or return active existing one.

        Returns (conversation_id, messages, created_new).
        """
        ref_now = now_utc or datetime.now(UTC)
        reminder_due = None if is_eval else (ref_now + timedelta(hours=reminder_hours))
        key_hash = hash_api_key(tms_api_key)
        key_enc = self._cipher.encrypt_text(tms_api_key)

        async with short_tx(self._sf) as session:
            existing = (
                await session.execute(
                    text(
                        """
                        SELECT conversation_id FROM conversations
                        WHERE tenant_scope = :scope AND awb = :awb
                          AND state IN ('NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE')
                        """
                    ),
                    {"scope": tenant_scope, "awb": awb},
                )
            ).first()
            if existing is not None:
                cid = str(existing[0])
                msgs = await self._load_outbound_texts(session, cid)
                return (cid, msgs, False)

            try:
                async with session.begin_nested():
                    await session.execute(
                        text(
                            """
                            INSERT INTO conversations (
                                conversation_id, tenant_scope, awb, is_eval, reason_code,
                                tms_api_key_hash, tms_api_key_enc, session_token_hash,
                                state, language, last_message_preview_safe,
                                reminder_due_at
                            ) VALUES (
                                :cid, :scope, :awb, :is_eval, :reason,
                                :kh, :kenc, :shash,
                                'OPEN', :lang, :preview,
                                :rdue
                            )
                            """
                        ),
                        {
                            "cid": conversation_id,
                            "scope": tenant_scope,
                            "awb": awb,
                            "is_eval": is_eval,
                            "reason": reason_code,
                            "kh": key_hash,
                            "kenc": key_enc,
                            "shash": session_token_hash,
                            "lang": language,
                            "preview": opener_template_key,
                            "rdue": reminder_due,
                        },
                    )
            except IntegrityError:
                # Concurrent start race: partial unique index won -> return existing!
                existing = (
                    await session.execute(
                        text(
                            """
                            SELECT conversation_id FROM conversations
                            WHERE tenant_scope = :scope AND awb = :awb
                              AND state IN ('NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE')
                            """
                        ),
                        {"scope": tenant_scope, "awb": awb},
                    )
                ).first()
                if existing is None:
                    raise
                cid = str(existing[0])
                msgs = await self._load_outbound_texts(session, cid)
                return (cid, msgs, False)

            await session.execute(
                text(
                    """
                    INSERT INTO messages (
                        conversation_id, direction, sender, template_id,
                        body_enc, body_preview_safe
                    ) VALUES (:cid, 'outbound', 'agent', :tid, :benc, :prev)
                    """
                ),
                {
                    "cid": conversation_id,
                    "tid": opener_template_key,
                    "benc": self._cipher.encrypt_text(opener_text),
                    "prev": f"template:{opener_template_key}",
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, 'CONVERSATION_OPENED',
                        'agent', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": tenant_scope,
                    "awb": awb,
                    "cid": conversation_id,
                    "meta": json.dumps(
                        {"template_id": opener_template_key, "language": language, "eval": is_eval}
                    ),
                },
            )
            # Track ₹0.00 deterministic inference cost record idempotently (G1 honesty!)
            await session.execute(
                text(
                    """
                    INSERT INTO cost_records (
                        conversation_id, idempotency_ref, category, units,
                        cost_inr, model_or_channel
                    ) VALUES (:cid, :iref, 'llm_tokens', 0, 0.0000, 'local_rules_v1')
                    ON CONFLICT (idempotency_ref) DO NOTHING
                    """
                ),
                {"cid": conversation_id, "iref": f"conv_open:{conversation_id}"},
            )
            return (conversation_id, [opener_text], True)

    async def _load_outbound_texts(
        self,
        session: AsyncSession,
        conversation_id: str,
    ) -> list[str]:
        rows = (
            await session.execute(
                text(
                    "SELECT body_enc FROM messages "
                    "WHERE conversation_id = :cid AND direction = 'outbound' "
                    "ORDER BY created_at, id LIMIT 1"
                ),
                {"cid": conversation_id},
            )
        ).fetchall()
        texts: list[str] = []
        for row in rows:
            if row[0] is not None:
                texts.append(self._cipher.decrypt_text(bytes(row[0])))
        return texts

    async def is_globally_opted_out(
        self,
        tenant_scope: str,
        phone_hash: str,
        *,
        is_eval: bool,
    ) -> bool:
        scope = opt_out_scope_for(tenant_scope, is_eval=is_eval)
        async with short_tx(self._sf) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT 1 FROM opt_out_records "
                        "WHERE scope = :scope AND phone_hash = :ph AND status = 'OPTED_OUT'"
                    ),
                    {"scope": scope, "ph": phone_hash},
                )
            ).first()
        return row is not None

    async def claim_inbound_request(
        self,
        conversation_id: str,
        request_id: str,
    ) -> InboundClaimResult:
        """Atomically claim X-Request-Id BEFORE acting (reaps stale >60s PROCESSING)."""
        async with short_tx(self._sf) as session:
            # Verify conversation exists first to avoid FK crash on bogus id.
            exists = (
                await session.execute(
                    text("SELECT 1 FROM conversations WHERE conversation_id = :cid"),
                    {"cid": conversation_id},
                )
            ).first()
            if exists is None:
                raise AppError("not_found", "Conversation not found.", http_status=404)

            inserted = await session.execute(
                text(
                    """
                    INSERT INTO inbound_requests (conversation_id, request_id, status)
                    VALUES (:cid, :rid, 'PROCESSING')
                    ON CONFLICT (conversation_id, request_id) DO NOTHING
                    """
                ),
                {"cid": conversation_id, "rid": request_id},
            )
            if _rowcount(inserted) > 0:
                return InboundClaimResult(outcome="claimed")

            row = (
                await session.execute(
                    text(
                        """
                        SELECT status, response_json, claimed_at
                        FROM inbound_requests
                        WHERE conversation_id = :cid AND request_id = :rid
                        """
                    ),
                    {"cid": conversation_id, "rid": request_id},
                )
            ).first()
            if row is None:
                return InboundClaimResult(outcome="in_progress")
            status, resp_json, _claimed_at = row[0], row[1], row[2]
            if status == "COMPLETED" and isinstance(resp_json, dict):
                return InboundClaimResult(outcome="replay", response_json=resp_json)
            if status == "FAILED":
                await session.execute(
                    text(
                        """
                        UPDATE inbound_requests
                        SET status = 'PROCESSING', claimed_at = now(), completed_at = NULL
                        WHERE conversation_id = :cid AND request_id = :rid
                        """
                    ),
                    {"cid": conversation_id, "rid": request_id},
                )
                return InboundClaimResult(outcome="claimed")
            return InboundClaimResult(outcome="in_progress")

    async def complete_inbound_request(
        self,
        conversation_id: str,
        request_id: str,
        response_json: dict[str, Any],
        *,
        status: str = "COMPLETED",
    ) -> None:
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    UPDATE inbound_requests
                    SET status = :st, response_json = CAST(:resp AS jsonb), completed_at = now()
                    WHERE conversation_id = :cid AND request_id = :rid
                    """
                ),
                {
                    "cid": conversation_id,
                    "rid": request_id,
                    "st": status,
                    "resp": json.dumps(response_json, ensure_ascii=False),
                },
            )

    async def acquire_turn_lease(
        self,
        conversation_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 30,
    ) -> ClaimedConversation | None:
        """Acquire short lease with fencing_token (never held across external HTTP calls)."""
        async with short_tx(self._sf) as session:
            exists = (
                await session.execute(
                    text("SELECT 1 FROM conversations WHERE conversation_id = :cid"),
                    {"cid": conversation_id},
                )
            ).first()
            if exists is None:
                raise AppError("not_found", "Conversation not found.", http_status=404)

            claimed: Any = (
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET lease_owner = :wid,
                            lease_until = now() + make_interval(secs => :secs),
                            fencing_token = fencing_token + 1,
                            updated_at = now()
                        WHERE conversation_id = :cid
                          AND (lease_until IS NULL OR lease_until < now())
                        RETURNING conversation_id, tenant_scope, awb, is_eval, reason_code,
                                  tms_api_key_hash, tms_api_key_enc, session_token_hash,
                                  state, language, takeover_active, confirmed_action_seq,
                                  pending_action_type, pending_action_enc, fencing_token
                        """
                    ),
                    {"cid": conversation_id, "wid": worker_id, "secs": lease_seconds},
                )
            ).first()
            if claimed is None:
                return None

            (
                cid,
                scope,
                awb,
                is_eval,
                reason_code,
                key_hash,
                key_enc,
                sess_hash,
                state,
                lang,
                takeover_active,
                confirmed_seq,
                pend_type,
                pend_enc,
                fencing_token,
            ) = claimed

            ship = (
                await session.execute(
                    text(
                        """
                        SELECT brand_id, cod_amount_inr, city, pincode, phone_hash, tms_opted_out
                        FROM shipments
                        WHERE tenant_scope = :scope AND awb = :awb
                        """
                    ),
                    {"scope": scope, "awb": awb},
                )
            ).first()
            if ship is None:
                raise AppError("not_found", "Shipment projection missing.", http_status=404)
            brand_id, cod_inr, city, pin, phone_hash, tms_opted_out = ship

            oo_scope = opt_out_scope_for(scope, is_eval=bool(is_eval))
            oo_row = (
                await session.execute(
                    text(
                        "SELECT 1 FROM opt_out_records "
                        "WHERE scope = :sc AND phone_hash = :ph AND status = 'OPTED_OUT'"
                    ),
                    {"sc": oo_scope, "ph": phone_hash},
                )
            ).first()

            unresolved = (
                await session.execute(
                    text(
                        """
                        SELECT 1 FROM write_attempts
                        WHERE tenant_scope = :scope AND awb = :awb
                          AND status IN ('PENDING_WRITE', 'RECONCILING')
                          AND action_type <> 'opt_out'
                        LIMIT 1
                        """
                    ),
                    {"scope": scope, "awb": awb},
                )
            ).first()

            pending_obj: PendingConfirmation | None = None
            if pend_type and pend_enc is not None:
                raw_json = self._cipher.decrypt_text(bytes(pend_enc))
                payload = json.loads(raw_json)
                pending_obj = PendingConfirmation(outcome_type=pend_type, payload=payload)

            # Derive consecutive clarify_count from timeline_events (zero migration needed).
            recent_events = (
                await session.execute(
                    text(
                        """
                        SELECT event_type FROM timeline_events
                        WHERE conversation_id = :cid
                        ORDER BY event_id DESC
                        LIMIT 5
                        """
                    ),
                    {"cid": cid},
                )
            ).fetchall()
            clarify_count = 0
            for ev_row in recent_events:
                if str(ev_row[0]) == "CLARIFY_PROMPTED":
                    clarify_count += 1
                else:
                    break

            return ClaimedConversation(
                conversation_id=str(cid),
                tenant_scope=str(scope),
                awb=str(awb),
                is_eval=bool(is_eval),
                brand_id=str(brand_id),
                reason_code=reason_code,
                cod_amount_inr=Decimal(str(cod_inr)),
                shipment_city=str(city),
                shipment_pincode=str(pin),
                phone_hash=str(phone_hash),
                tms_opted_out=bool(tms_opted_out),
                tms_api_key=self._cipher.decrypt_text(bytes(key_enc)),
                tms_api_key_hash=str(key_hash),
                state=state,
                language=lang,
                takeover_active=bool(takeover_active),
                confirmed_action_seq=int(confirmed_seq),
                pending_confirmation=pending_obj,
                fencing_token=int(fencing_token),
                opted_out=bool(tms_opted_out) or (oo_row is not None) or (state == "OPTED_OUT"),
                has_unresolved_write=unresolved is not None,
                session_token_hash=str(sess_hash) if sess_hash else None,
                clarify_count=clarify_count,
            )

    async def release_lease(self, conversation_id: str, fencing_token: int) -> None:
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    UPDATE conversations
                    SET lease_owner = NULL, lease_until = NULL, updated_at = now()
                    WHERE conversation_id = :cid AND fencing_token = :tok
                    """
                ),
                {"cid": conversation_id, "tok": fencing_token},
            )

    async def record_inbound_message(
        self,
        conversation_id: str,
        raw_text: str,
        *,
        request_id: str | None = None,
    ) -> None:
        async with short_tx(self._sf) as session:
            if request_id:
                await session.execute(
                    text(
                        """
                        INSERT INTO messages (
                            conversation_id, request_id, direction, sender,
                            body_enc, body_preview_safe
                        )
                        SELECT :cid, :rid, 'inbound', 'customer', :benc,
                               '[redacted customer message]'
                        WHERE NOT EXISTS (
                            SELECT 1 FROM messages
                            WHERE conversation_id = :cid
                              AND request_id = :rid
                              AND direction = 'inbound'
                        )
                        """
                    ),
                    {
                        "cid": conversation_id,
                        "rid": request_id,
                        "benc": self._cipher.encrypt_text(raw_text),
                    },
                )
            else:
                await session.execute(
                    text(
                        """
                        INSERT INTO messages (
                            conversation_id, request_id, direction, sender,
                            body_enc, body_preview_safe
                        ) VALUES (
                            :cid, NULL, 'inbound', 'customer', :benc,
                            '[redacted customer message]'
                        )
                        """
                    ),
                    {
                        "cid": conversation_id,
                        "benc": self._cipher.encrypt_text(raw_text),
                    },
                )

    async def commit_non_write_turn(
        self,
        claimed: ClaimedConversation,
        *,
        next_state: ConversationState,
        language: LanguageCode,
        template_key: str | None,
        reply_text: str | None,
        pending: PendingConfirmation | None,
        event_type: str,
        intent_id: str,
        opt_out_triggered: bool = False,
        clear_reminder: bool = False,
    ) -> bool:
        """Commit non-write state transition guarded by fencing_token."""
        async with short_tx(self._sf) as session:
            if opt_out_triggered:
                oo_scope = opt_out_scope_for(claimed.tenant_scope, is_eval=claimed.is_eval)
                await session.execute(
                    text(
                        """
                        INSERT INTO opt_out_records (
                            scope, phone_hash, status, confirmation_sent,
                            source_tenant_scope, source_awb
                        ) VALUES (:sc, :ph, 'OPTED_OUT', false, :ts, :awb)
                        ON CONFLICT (scope, phone_hash) DO UPDATE SET
                            status = 'OPTED_OUT',
                            updated_at = now()
                        """
                    ),
                    {
                        "sc": oo_scope,
                        "ph": claimed.phone_hash,
                        "ts": claimed.tenant_scope,
                        "awb": claimed.awb,
                    },
                )

            pend_type = pending.outcome_type if pending else None
            pend_enc = (
                self._cipher.encrypt_text(json.dumps(pending.payload, ensure_ascii=False))
                if pending
                else None
            )
            preview = f"template:{template_key}" if template_key else event_type

            res = await session.execute(
                text(
                    """
                    UPDATE conversations
                    SET state = :st,
                        language = :lang,
                        pending_action_type = :ptype,
                        pending_action_enc = :penc,
                        last_message_preview_safe = :prev,
                        reminder_due_at = CASE WHEN :clr THEN NULL ELSE reminder_due_at END,
                        lease_owner = NULL,
                        lease_until = NULL,
                        updated_at = now()
                    WHERE conversation_id = :cid
                      AND fencing_token = :tok
                      AND (:is_oo = true OR :is_takeover_block = true OR takeover_active = false)
                    """
                ),
                {
                    "cid": claimed.conversation_id,
                    "tok": claimed.fencing_token,
                    "st": next_state,
                    "lang": language,
                    "ptype": pend_type,
                    "penc": pend_enc,
                    "prev": preview,
                    "clr": clear_reminder or opt_out_triggered,
                    "is_oo": opt_out_triggered,
                    "is_takeover_block": event_type == "blocked_takeover_active",
                },
            )
            if _rowcount(res) == 0:
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET lease_owner = NULL, lease_until = NULL, updated_at = now()
                        WHERE conversation_id = :cid AND fencing_token = :tok
                        """
                    ),
                    {"cid": claimed.conversation_id, "tok": claimed.fencing_token},
                )
                return False

            if reply_text is not None and template_key is not None:
                await session.execute(
                    text(
                        """
                        INSERT INTO messages (
                            conversation_id, direction, sender, template_id,
                            body_enc, body_preview_safe
                        ) VALUES (:cid, 'outbound', 'agent', :tid, :benc, :prev)
                        """
                    ),
                    {
                        "cid": claimed.conversation_id,
                        "tid": template_key,
                        "benc": self._cipher.encrypt_text(reply_text),
                        "prev": f"template:{template_key}",
                    },
                )
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, :etype, 'agent', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": claimed.tenant_scope,
                    "awb": claimed.awb,
                    "cid": claimed.conversation_id,
                    "etype": event_type.upper(),
                    "meta": json.dumps({"intent_id": intent_id, "language": language}),
                },
            )
            return True

    async def begin_fenced_write(
        self,
        claimed: ClaimedConversation,
        *,
        action_type: OutcomeType | str,
        payload: dict[str, Any],
    ) -> tuple[int, str]:
        """Pre-write tx checking fencing_token, takeover_active, and opt_out BEFORE HTTP.

        Increments confirmed_action_seq so A -> B -> A always gets a fresh key (TMS-Q1).
        """
        async with short_tx(self._sf) as session:
            # Re-check global/eval opt-out right before queueing write!
            oo_scope = opt_out_scope_for(claimed.tenant_scope, is_eval=claimed.is_eval)
            oo = (
                await session.execute(
                    text(
                        "SELECT 1 FROM opt_out_records "
                        "WHERE scope = :sc AND phone_hash = :ph AND status = 'OPTED_OUT'"
                    ),
                    {"sc": oo_scope, "ph": claimed.phone_hash},
                )
            ).first()
            if oo is not None and action_type != "opt_out":
                raise AppError(
                    "customer_opted_out",
                    "Customer opted out before write could start.",
                    http_status=409,
                )

            seq_row = (
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET confirmed_action_seq = confirmed_action_seq + 1,
                            state = CASE
                                WHEN :atype = 'opt_out' THEN 'OPTED_OUT'
                                ELSE 'PENDING_WRITE'
                            END,
                            lease_until = now() + interval '30 seconds',
                            updated_at = now()
                        WHERE conversation_id = :cid
                          AND fencing_token = :tok
                          AND (:atype = 'opt_out' OR takeover_active = false)
                        RETURNING confirmed_action_seq
                        """
                    ),
                    {
                        "cid": claimed.conversation_id,
                        "tok": claimed.fencing_token,
                        "atype": action_type,
                    },
                )
            ).first()
            if seq_row is None:
                raise AppError(
                    "conversation_conflict",
                    "Turn lease expired or ops takeover became active.",
                    http_status=409,
                )

            seq = int(seq_row[0])
            idem_key = compute_idempotency_key(claimed.conversation_id, seq, action_type, payload)
            try:
                await session.execute(
                    text(
                        """
                        INSERT INTO write_attempts (
                            tenant_scope, awb, conversation_id, action_seq,
                            action_type, idempotency_key, payload_enc,
                            status, attempt_count, fencing_token
                        ) VALUES (
                            :scope, :awb, :cid, :seq,
                            :atype, :ikey, :penc,
                            'PENDING_WRITE', 1, :tok
                        )
                        """
                    ),
                    {
                        "scope": claimed.tenant_scope,
                        "awb": claimed.awb,
                        "cid": claimed.conversation_id,
                        "seq": seq,
                        "atype": action_type,
                        "ikey": idem_key,
                        "penc": self._cipher.encrypt_text(json.dumps(payload, ensure_ascii=False)),
                        "tok": claimed.fencing_token,
                    },
                )
            except IntegrityError as exc:
                raise AppError(
                    "unresolved_write_in_progress",
                    "Another write is already unresolved for this shipment.",
                    http_status=409,
                ) from exc

            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, 'WRITE_QUEUED', 'agent', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": claimed.tenant_scope,
                    "awb": claimed.awb,
                    "cid": claimed.conversation_id,
                    "meta": json.dumps({"action_type": action_type, "action_seq": seq}),
                },
            )
            return (seq, idem_key)

    async def complete_fenced_write(
        self,
        claimed: ClaimedConversation,
        *,
        action_seq: int,
        action_type: str,
        status: str,  # "SUCCEEDED" | "FAILED" | "PENDING_WRITE"
        next_state: ConversationState,
        language: LanguageCode,
        template_key: str | None,
        reply_text: str | None,
        reconciled: bool = False,
        error_code: str | None = None,
        payment_link: str | None = None,
        tms_opted_out: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """Post-write tx verifying fencing_token before committing state/timeline/reply."""
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    UPDATE write_attempts
                    SET status = :wst,
                        last_error_code = :err,
                        updated_at = now()
                    WHERE conversation_id = :cid
                      AND action_seq = :seq
                      AND fencing_token = :tok
                    """
                ),
                {
                    "cid": claimed.conversation_id,
                    "seq": action_seq,
                    "tok": claimed.fencing_token,
                    "wst": status,
                    "err": error_code,
                },
            )
            if tms_opted_out:
                await session.execute(
                    text(
                        "UPDATE shipments SET tms_opted_out = true, synced_at = now() "
                        "WHERE tenant_scope = :scope AND awb = :awb"
                    ),
                    {"scope": claimed.tenant_scope, "awb": claimed.awb},
                )
            if status == "SUCCEEDED":
                await self._apply_shipment_projection(
                    session,
                    tenant_scope=claimed.tenant_scope,
                    awb=claimed.awb,
                    action_type=action_type,
                    payload=payload or {},
                    payment_link=payment_link,
                )
            elif payment_link:
                await self._apply_shipment_projection(
                    session,
                    tenant_scope=claimed.tenant_scope,
                    awb=claimed.awb,
                    action_type="prepaid",
                    payload=payload or {},
                    payment_link=payment_link,
                )

            set_resolved = next_state in {"RESOLVED", "RTO_CONFIRMED"}
            res = await session.execute(
                text(
                    """
                    UPDATE conversations
                    SET state = :st,
                        language = :lang,
                        pending_action_type = NULL,
                        pending_action_enc = NULL,
                        last_message_preview_safe = :prev,
                        reminder_due_at = NULL,
                        resolved_at = CASE WHEN :set_resolved THEN now() ELSE resolved_at END,
                        lease_owner = NULL,
                        lease_until = NULL,
                        updated_at = now()
                    WHERE conversation_id = :cid AND fencing_token = :tok
                    """
                ),
                {
                    "cid": claimed.conversation_id,
                    "tok": claimed.fencing_token,
                    "st": next_state,
                    "lang": language,
                    "prev": f"template:{template_key}" if template_key else action_type,
                    "set_resolved": set_resolved,
                },
            )
            if _rowcount(res) == 0:
                return False

            if reply_text is not None and template_key is not None:
                await session.execute(
                    text(
                        """
                        INSERT INTO messages (
                            conversation_id, direction, sender, template_id,
                            body_enc, body_preview_safe
                        ) VALUES (:cid, 'outbound', 'agent', :tid, :benc, :prev)
                        """
                    ),
                    {
                        "cid": claimed.conversation_id,
                        "tid": template_key,
                        "benc": self._cipher.encrypt_text(reply_text),
                        "prev": f"template:{template_key}",
                    },
                )

            event_name = (
                "WRITE_RECONCILED"
                if (status == "SUCCEEDED" and reconciled)
                else ("WRITE_SUCCEEDED" if status == "SUCCEEDED" else "WRITE_FAILED")
            )
            if status == "PENDING_WRITE":
                event_name = "WRITE_UNCERTAIN_PENDING_RECONCILE"
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, :etype, 'agent', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": claimed.tenant_scope,
                    "awb": claimed.awb,
                    "cid": claimed.conversation_id,
                    "etype": event_name,
                    "meta": json.dumps(
                        {
                            "action_type": action_type,
                            "action_seq": action_seq,
                            "reconciled": reconciled,
                            "error_code": error_code,
                        }
                    ),
                },
            )
            return True

    async def _apply_shipment_projection(
        self,
        session: AsyncSession,
        *,
        tenant_scope: str,
        awb: str,
        action_type: str,
        payload: dict[str, Any],
        payment_link: str | None = None,
    ) -> None:
        """Keep shipments table synced with confirmed TMS outcomes so /ops stays accurate."""
        if action_type == "reattempt":
            raw_date = payload.get("date")
            raw_slot = payload.get("slot")
            parsed_date = date.fromisoformat(str(raw_date)) if raw_date else None
            slot_val = (
                str(raw_slot) if raw_slot in {"morning", "afternoon", "evening"} else None
            )
            await session.execute(
                text(
                    """
                    UPDATE shipments
                    SET tms_status = 'REATTEMPT_SCHEDULED',
                        next_attempt_date = CAST(:nd AS date),
                        next_attempt_slot = CAST(:ns AS text),
                        synced_at = now()
                    WHERE tenant_scope = :scope AND awb = :awb
                    """
                ),
                {"scope": tenant_scope, "awb": awb, "nd": parsed_date, "ns": slot_val},
            )
        elif action_type == "address_update":
            city = str(payload.get("city") or "").strip()
            pincode = str(payload.get("pincode") or "").strip()
            line1 = str(payload.get("line1") or "").strip()
            if city and len(pincode) == 6 and pincode.isdigit():
                await session.execute(
                    text(
                        """
                        UPDATE shipments
                        SET city = :city,
                            pincode = :pin,
                            address_enc = COALESCE(:aenc, address_enc),
                            synced_at = now()
                        WHERE tenant_scope = :scope AND awb = :awb
                        """
                    ),
                    {
                        "scope": tenant_scope,
                        "awb": awb,
                        "city": city,
                        "pin": pincode,
                        "aenc": self._cipher.encrypt_text(line1) if line1 else None,
                    },
                )
        elif action_type == "prepaid":
            await session.execute(
                text(
                    """
                    UPDATE shipments
                    SET payment_mode = 'PREPAID_PENDING',
                        payment_link_enc = COALESCE(:penc, payment_link_enc),
                        payment_link_sent_at = COALESCE(payment_link_sent_at, now()),
                        synced_at = now()
                    WHERE tenant_scope = :scope AND awb = :awb
                    """
                ),
                {
                    "scope": tenant_scope,
                    "awb": awb,
                    "penc": self._cipher.encrypt_text(payment_link) if payment_link else None,
                },
            )
        elif action_type == "rto":
            await session.execute(
                text(
                    """
                    UPDATE shipments
                    SET tms_status = 'RTO_CONFIRMED', synced_at = now()
                    WHERE tenant_scope = :scope AND awb = :awb
                    """
                ),
                {"scope": tenant_scope, "awb": awb},
            )
        elif action_type == "opt_out":
            await session.execute(
                text(
                    """
                    UPDATE shipments
                    SET tms_opted_out = true, synced_at = now()
                    WHERE tenant_scope = :scope AND awb = :awb
                    """
                ),
                {"scope": tenant_scope, "awb": awb},
            )

    async def list_ops_conversations(
        self,
        *,
        status: str | None = None,
        reason_code: str | None = None,
        brand: str | None = None,
        language: str | None = None,
        escalated: bool | None = None,
        takeover_active: bool | None = None,
        include_eval: bool = False,
        cursor: str | None = None,
        limit: int = 25,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Safe projection listing (zero N-row decryption; masked phone_last4; keyset cursor)."""
        lim = max(1, min(limit, 100))
        params: dict[str, Any] = {
            "include_eval": include_eval,
            "status": status,
            "reason": reason_code,
            "brand": brand.strip().lower() if brand and brand.strip() else None,
            "lang": language,
            "escalated_only": bool(escalated is True),
            "to_active": takeover_active,
            "cursor": cursor.strip() if cursor and cursor.strip() else None,
            "lim": lim + 1,
        }
        query = """
            SELECT c.conversation_id, c.awb, s.brand_id, c.reason_code,
                   c.language, c.state, c.takeover_active, s.tms_opted_out,
                   s.city, s.phone_last4, c.last_message_preview_safe, c.updated_at
            FROM conversations c
            JOIN shipments s ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
            WHERE (:include_eval = true OR c.is_eval = false)
              AND (CAST(:status AS text) IS NULL OR c.state = CAST(:status AS text))
              AND (CAST(:reason AS text) IS NULL OR c.reason_code = CAST(:reason AS text))
              AND (CAST(:brand AS text) IS NULL OR s.brand_id = CAST(:brand AS text))
              AND (CAST(:lang AS text) IS NULL OR c.language = CAST(:lang AS text))
              AND (:escalated_only = false OR c.state IN ('ESCALATED_TO_OPS', 'CLOSED_ABUSE'))
              AND (
                  CAST(:to_active AS boolean) IS NULL
                  OR c.takeover_active = CAST(:to_active AS boolean)
              )
              AND (
                  CAST(:cursor AS text) IS NULL
                  OR (c.updated_at, c.conversation_id) < (
                      SELECT cur.updated_at, cur.conversation_id
                      FROM conversations cur
                      WHERE cur.conversation_id = CAST(:cursor AS text)
                  )
              )
            ORDER BY c.updated_at DESC, c.conversation_id DESC
            LIMIT :lim
        """
        async with short_tx(self._sf) as session:
            rows = (await session.execute(text(query), params)).fetchall()

        has_more = len(rows) > lim
        sliced = rows[:lim]
        data = [
            {
                "conversation_id": str(r[0]),
                "awb": str(r[1]),
                "brand": str(r[2]),
                "reason_code": str(r[3]),
                "language": str(r[4]),
                "state": str(r[5]),
                "takeover_active": bool(r[6]),
                "opted_out": bool(r[7]) or str(r[5]) == "OPTED_OUT",
                "city": str(r[8]),
                "masked_phone": f"XXXXXX{r[9]}" if r[9] else "XXXXXX----",
                "last_message_preview": str(r[10] or ""),
                "updated_at": r[11].astimezone(UTC).isoformat().replace("+00:00", "Z"),
            }
            for r in sliced
        ]
        next_cursor = data[-1]["conversation_id"] if has_more and data else None
        return (data, next_cursor)

    async def get_ops_conversation_detail(self, conversation_id: str) -> dict[str, Any] | None:
        async with short_tx(self._sf) as session:
            conv_row = (
                await session.execute(
                    text(
                        """
                        SELECT c.conversation_id, c.tenant_scope, c.awb, s.brand_id,
                               c.reason_code, c.language, c.state, c.takeover_active,
                               s.tms_opted_out, s.city, s.pincode, s.phone_last4,
                               s.phone_hash, c.is_eval, c.confirmed_action_seq,
                               c.created_at, c.updated_at,
                               s.tms_status, s.payment_mode, s.cod_amount_inr,
                               s.next_attempt_date, s.next_attempt_slot,
                               s.payment_link_sent_at
                        FROM conversations c
                        JOIN shipments s ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                        WHERE c.conversation_id = :cid
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).first()
            if conv_row is None:
                return None

            msgs = (
                await session.execute(
                    text(
                        """
                        SELECT id, direction, sender, template_id, body_preview_safe, created_at
                        FROM messages
                        WHERE conversation_id = :cid
                        ORDER BY created_at, id
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).fetchall()
            writes = (
                await session.execute(
                    text(
                        """
                        SELECT write_id, action_seq, action_type, status,
                               attempt_count, last_error_code, created_at, updated_at
                        FROM write_attempts
                        WHERE conversation_id = :cid
                        ORDER BY action_seq
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).fetchall()
            timeline = (
                await session.execute(
                    text(
                        """
                        SELECT event_id, event_type, actor, metadata_redacted, occurred_at
                        FROM timeline_events
                        WHERE conversation_id = :cid
                        ORDER BY occurred_at, event_id
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).fetchall()

        return {
            "conversation": {
                "conversation_id": str(conv_row[0]),
                "awb": str(conv_row[2]),
                "reason_code": str(conv_row[4]),
                "language": str(conv_row[5]),
                "state": str(conv_row[6]),
                "takeover_active": bool(conv_row[7]),
                "opted_out": bool(conv_row[8]) or str(conv_row[6]) == "OPTED_OUT",
                "is_eval": bool(conv_row[13]),
                "confirmed_action_seq": int(conv_row[14]),
                "created_at": conv_row[15].astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "updated_at": conv_row[16].astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
            "shipment": {
                "awb": str(conv_row[2]),
                "brand": str(conv_row[3]),
                "city": str(conv_row[9]),
                "pincode": str(conv_row[10]),
                "masked_phone": f"XXXXXX{conv_row[11]}" if conv_row[11] else "XXXXXX----",
                "tms_status": str(conv_row[17]),
                "payment_mode": str(conv_row[18]),
                "cod_amount_inr": float(conv_row[19]),
                "next_attempt_date": conv_row[20].isoformat() if conv_row[20] else None,
                "next_attempt_slot": str(conv_row[21]) if conv_row[21] else None,
                "payment_link_sent": conv_row[22] is not None,
            },
            "messages": [
                {
                    "id": int(m[0]),
                    "direction": str(m[1]),
                    "sender": str(m[2]),
                    "template_id": m[3],
                    "preview": str(m[4] or ""),
                    "created_at": m[5].astimezone(UTC).isoformat().replace("+00:00", "Z"),
                }
                for m in msgs
            ],
            "write_attempts": [
                {
                    "write_id": int(w[0]),
                    "action_seq": int(w[1]),
                    "action_type": str(w[2]),
                    "status": str(w[3]),
                    "attempt_count": int(w[4]),
                    "last_error_code": w[5],
                    "created_at": w[6].astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "updated_at": w[7].astimezone(UTC).isoformat().replace("+00:00", "Z"),
                }
                for w in writes
            ],
            "timeline": [
                {
                    "event_id": int(t[0]),
                    "event_type": str(t[1]),
                    "actor": str(t[2]),
                    "metadata": t[3] if isinstance(t[3], dict) else {},
                    "occurred_at": t[4].astimezone(UTC).isoformat().replace("+00:00", "Z"),
                }
                for t in timeline
            ],
        }

    async def set_takeover(
        self,
        conversation_id: str,
        *,
        active: bool,
        note: str | None = None,
        expected_updated_at: datetime | None = None,
    ) -> dict[str, Any]:
        async with short_tx(self._sf) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT tenant_scope, awb, updated_at FROM conversations "
                        "WHERE conversation_id = :cid"
                    ),
                    {"cid": conversation_id},
                )
            ).first()
            if row is None:
                raise AppError("not_found", "Conversation not found.", http_status=404)
            scope, awb, cur_updated = str(row[0]), str(row[1]), row[2]
            if expected_updated_at is not None and abs(
                (cur_updated - expected_updated_at).total_seconds()
            ) > 1.0:
                raise AppError(
                    "takeover_conflict",
                    "Conversation was updated concurrently. Refresh and retry.",
                    http_status=409,
                )
            updated = (
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET takeover_active = :act,
                            reminder_due_at = CASE WHEN :act THEN NULL ELSE reminder_due_at END,
                            updated_at = now()
                        WHERE conversation_id = :cid
                        RETURNING updated_at
                        """
                    ),
                    {"cid": conversation_id, "act": active},
                )
            ).first()
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, :etype, 'ops', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": scope,
                    "awb": awb,
                    "cid": conversation_id,
                    "etype": "TAKEOVER_ENABLED" if active else "TAKEOVER_RELEASED",
                    "meta": json.dumps({"note_present": bool(note)}),
                },
            )
            ts = updated[0] if updated else datetime.now(UTC)
            return {
                "conversation_id": conversation_id,
                "takeover_active": active,
                "updated_at": ts.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            }

    async def send_ops_manual_message(
        self,
        conversation_id: str,
        text_body: str,
    ) -> dict[str, Any]:
        """Enforces BOTH opt_out (409 customer_opted_out) AND takeover_active (409)."""
        async with short_tx(self._sf) as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT c.tenant_scope, c.awb, c.is_eval, c.state,
                               c.takeover_active, s.phone_hash, s.tms_opted_out
                        FROM conversations c
                        JOIN shipments s ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                        WHERE c.conversation_id = :cid
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).first()
            if row is None:
                raise AppError("not_found", "Conversation not found.", http_status=404)
            scope, awb, is_eval, state, takeover, phone_hash, tms_opted = row
            oo_scope = opt_out_scope_for(str(scope), is_eval=bool(is_eval))
            oo = (
                await session.execute(
                    text(
                        "SELECT 1 FROM opt_out_records "
                        "WHERE scope = :sc AND phone_hash = :ph AND status = 'OPTED_OUT'"
                    ),
                    {"sc": oo_scope, "ph": str(phone_hash)},
                )
            ).first()
            if bool(tms_opted) or oo is not None or str(state) == "OPTED_OUT":
                raise AppError(
                    "customer_opted_out",
                    "Cannot send messages to an opted-out customer.",
                    http_status=409,
                )
            if not bool(takeover):
                raise AppError(
                    "takeover_required",
                    "Enable human takeover before sending manual replies.",
                    http_status=409,
                )

            msg = (
                await session.execute(
                    text(
                        """
                        INSERT INTO messages (
                            conversation_id, direction, sender,
                            body_enc, body_preview_safe
                        ) VALUES (:cid, 'outbound', 'ops', :benc, 'ops_manual_reply')
                        RETURNING id, created_at
                        """
                    ),
                    {"cid": conversation_id, "benc": self._cipher.encrypt_text(text_body)},
                )
            ).first()
            await session.execute(
                text(
                    """
                    UPDATE conversations
                    SET last_message_preview_safe = 'ops_manual_reply',
                        reminder_due_at = NULL,
                        updated_at = now()
                    WHERE conversation_id = :cid
                    """
                ),
                {"cid": conversation_id},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, 'OPS_MANUAL_REPLY', 'ops', '{}'::jsonb
                    )
                    """
                ),
                {"scope": str(scope), "awb": str(awb), "cid": conversation_id},
            )
            mid = int(msg[0]) if msg else 0
            ts = msg[1] if msg else datetime.now(UTC)
            return {
                "message_id": mid,
                "sender": "ops",
                "created_at": ts.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            }

    async def get_chat_messages(
        self,
        conversation_id: str,
        session_token: str,
    ) -> list[dict[str, Any]]:
        expected_hash = hash_session_token(session_token)
        async with short_tx(self._sf) as session:
            conv = (
                await session.execute(
                    text(
                        "SELECT session_token_hash FROM conversations "
                        "WHERE conversation_id = :cid"
                    ),
                    {"cid": conversation_id},
                )
            ).first()
            if conv is None:
                raise AppError("not_found", "Conversation not found.", http_status=404)
            import hmac

            stored = str(conv[0] or "")
            if not stored or not hmac.compare_digest(stored, expected_hash):
                raise AppError("unauthorized", "Invalid session token.", http_status=401)
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, direction, sender, body_enc, created_at
                        FROM messages
                        WHERE conversation_id = :cid
                        ORDER BY created_at, id
                        """
                    ),
                    {"cid": conversation_id},
                )
            ).fetchall()
        return [
            {
                "id": int(r[0]),
                "direction": str(r[1]),
                "sender": str(r[2]),
                "text": self._cipher.decrypt_text(bytes(r[3])) if r[3] is not None else "",
                "created_at": r[4].astimezone(UTC).isoformat().replace("+00:00", "Z"),
            }
            for r in rows
        ]

    async def verify_chat_session(self, conversation_id: str, session_token: str) -> None:
        import hmac

        expected_hash = hash_session_token(session_token)
        async with short_tx(self._sf) as session:
            row = (
                await session.execute(
                    text(
                        "SELECT session_token_hash FROM conversations "
                        "WHERE conversation_id = :cid"
                    ),
                    {"cid": conversation_id},
                )
            ).first()
        if row is None:
            raise AppError("not_found", "Conversation not found.", http_status=404)
        stored = str(row[0] or "")
        if not stored or not hmac.compare_digest(stored, expected_hash):
            raise AppError("unauthorized", "Invalid session token.", http_status=401)

    async def claim_due_reminders(self) -> tuple[int, int]:
        """Claim live due reminders (IST 09:00-20:59, SKIP LOCKED, no double 'eval:' prefix).

        Returns (reminders_sent, reminders_skipped).
        """
        async with short_tx(self._sf) as session:
            rows = (
                await session.execute(
                    text(
                        """
                        WITH due AS (
                            SELECT c.conversation_id
                            FROM conversations c
                            JOIN shipments s
                              ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                            WHERE c.is_eval = false
                              AND c.reminder_due_at <= now()
                              AND c.reminder_due_at >= now() - interval '24 hours'
                              AND c.reminder_sent_at IS NULL
                              AND c.state IN ('OPEN','AWAITING_CONFIRMATION')
                              AND (c.lease_until IS NULL OR c.lease_until < now())
                              AND EXTRACT(HOUR FROM (now() AT TIME ZONE 'Asia/Kolkata'))
                                  BETWEEN 9 AND 20
                            ORDER BY c.reminder_due_at
                            LIMIT 20
                            FOR UPDATE OF c SKIP LOCKED
                        )
                        UPDATE conversations c
                        SET reminder_sent_at = CASE
                                WHEN c.takeover_active OR EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND (
                                          s.tms_opted_out = true
                                          OR s.tms_status IN ('DELIVERED','RTO_CONFIRMED')
                                          OR EXISTS (
                                              SELECT 1 FROM opt_out_records o
                                              WHERE o.phone_hash = s.phone_hash
                                                AND o.scope = CASE
                                                    WHEN c.is_eval THEN c.tenant_scope
                                                    ELSE 'live'
                                                END
                                                AND o.status = 'OPTED_OUT'
                                          )
                                      )
                                ) THEN NULL
                                ELSE now()
                            END,
                            reminder_skip_reason = CASE
                                WHEN c.takeover_active THEN 'takeover_active'
                                WHEN EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND s.tms_status IN ('DELIVERED','RTO_CONFIRMED')
                                ) THEN 'terminal_tms_status'
                                WHEN EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND (
                                          s.tms_opted_out = true
                                          OR EXISTS (
                                              SELECT 1 FROM opt_out_records o
                                              WHERE o.phone_hash = s.phone_hash
                                                AND o.scope = CASE
                                                    WHEN c.is_eval THEN c.tenant_scope
                                                    ELSE 'live'
                                                END
                                                AND o.status = 'OPTED_OUT'
                                          )
                                      )
                                ) THEN 'opted_out'
                                ELSE NULL
                            END,
                            reminder_due_at = NULL,
                            updated_at = now()
                        FROM due
                        WHERE c.conversation_id = due.conversation_id
                        RETURNING c.conversation_id, c.tenant_scope, c.awb,
                                  c.language, c.reminder_skip_reason
                        """
                    )
                )
            ).fetchall()

            sent = 0
            skipped = 0
            for cid, scope, awb, lang, skip_reason in rows:
                if skip_reason is not None:
                    skipped += 1
                    await session.execute(
                        text(
                            """
                            INSERT INTO timeline_events (
                                tenant_scope, awb, conversation_id, event_type,
                                actor, metadata_redacted
                            ) VALUES (
                                :scope, :awb, :cid, 'REMINDER_SKIPPED',
                                'system', CAST(:meta AS jsonb)
                            )
                            """
                        ),
                        {
                            "scope": str(scope),
                            "awb": str(awb),
                            "cid": str(cid),
                            "meta": json.dumps({"reason": str(skip_reason)}),
                        },
                    )
                else:
                    sent += 1
                    lang_str = str(lang)
                    lang_code: LanguageCode = (
                        "hi"
                        if lang_str == "hi"
                        else (
                            "hinglish"
                            if lang_str == "hinglish"
                            else ("ta" if lang_str == "ta" else "en")
                        )
                    )
                    rem_text, _ = render_template(
                        "reminder_single",
                        lang_code,
                        brand="Dellivery Partner",
                        awb=str(awb),
                    )
                    await session.execute(
                        text(
                            """
                            INSERT INTO messages (
                                conversation_id, direction, sender, template_id,
                                body_enc, body_preview_safe
                            ) VALUES (
                                :cid, 'outbound', 'agent', 'reminder_single',
                                :benc, 'template:reminder_single'
                            )
                            """
                        ),
                        {"cid": str(cid), "benc": self._cipher.encrypt_text(rem_text)},
                    )
                    await session.execute(
                        text(
                            """
                            INSERT INTO timeline_events (
                                tenant_scope, awb, conversation_id, event_type,
                                actor, metadata_redacted
                            ) VALUES (
                                :scope, :awb, :cid, 'REMINDER_SENT',
                                'system', CAST(:meta AS jsonb)
                            )
                            """
                        ),
                        {
                            "scope": str(scope),
                            "awb": str(awb),
                            "cid": str(cid),
                            "meta": json.dumps({"language": str(lang)}),
                        },
                    )
            return (sent, skipped)

    async def escalate_unanswered_reminders(self, *, grace_hours: int = 2) -> int:
        """Hand conversations to ops once 1 reminder goes unanswered past grace window."""
        async with short_tx(self._sf) as session:
            rows = (
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET state = 'ESCALATED_TO_OPS',
                            updated_at = now()
                        WHERE is_eval = false
                          AND state IN ('OPEN', 'AWAITING_CONFIRMATION')
                          AND takeover_active = false
                          AND reminder_sent_at IS NOT NULL
                          AND reminder_sent_at <= now() - make_interval(hours => :hrs)
                          AND (lease_until IS NULL OR lease_until < now())
                        RETURNING conversation_id, tenant_scope, awb
                        """
                    ),
                    {"hrs": max(1, grace_hours)},
                )
            ).fetchall()
            for cid, scope, awb in rows:
                await session.execute(
                    text(
                        """
                        INSERT INTO timeline_events (
                            tenant_scope, awb, conversation_id, event_type,
                            actor, metadata_redacted
                        ) VALUES (
                            :scope, :awb, :cid, 'ESCALATED_NO_REPLY',
                            'system', CAST(:meta AS jsonb)
                        )
                        """
                    ),
                    {
                        "scope": str(scope),
                        "awb": str(awb),
                        "cid": str(cid),
                        "meta": json.dumps({"grace_hours": grace_hours}),
                    },
                )
            return len(rows)

    async def reap_stale_inbound_requests(self) -> int:
        """Mark stale PROCESSING request claims (>60s old with no active lease) FAILED."""
        async with short_tx(self._sf) as session:
            res = await session.execute(
                text(
                    """
                    UPDATE inbound_requests ir
                    SET status = 'FAILED', completed_at = now()
                    FROM conversations c
                    WHERE ir.conversation_id = c.conversation_id
                      AND ir.status = 'PROCESSING'
                      AND ir.claimed_at < now() - interval '60 seconds'
                      AND (c.lease_until IS NULL OR c.lease_until < now())
                    """
                )
            )
            return _rowcount(res)

    async def list_unresolved_writes(self, *, limit: int = 20) -> list[UnresolvedWriteRow]:
        async with short_tx(self._sf) as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT wa.write_id, wa.tenant_scope, wa.awb, wa.conversation_id,
                               wa.action_seq, wa.action_type, wa.idempotency_key,
                               wa.payload_enc, c.tms_api_key_enc, wa.attempt_count,
                               wa.created_at, c.language, s.brand_id, s.cod_amount_inr
                        FROM write_attempts wa
                        JOIN conversations c ON c.conversation_id = wa.conversation_id
                        JOIN shipments s
                          ON s.tenant_scope = wa.tenant_scope AND s.awb = wa.awb
                        WHERE wa.status IN ('PENDING_WRITE', 'RECONCILING')
                        ORDER BY wa.updated_at ASC
                        LIMIT :lim
                        """
                    ),
                    {"lim": limit},
                )
            ).fetchall()
        result: list[UnresolvedWriteRow] = []
        for r in rows:
            payload = json.loads(self._cipher.decrypt_text(bytes(r[7])))
            result.append(
                UnresolvedWriteRow(
                    write_id=int(r[0]),
                    tenant_scope=str(r[1]),
                    awb=str(r[2]),
                    conversation_id=str(r[3]),
                    action_seq=int(r[4]),
                    action_type=str(r[5]),
                    idempotency_key=str(r[6]),
                    payload=payload,
                    tms_api_key=self._cipher.decrypt_text(bytes(r[8])),
                    attempt_count=int(r[9]),
                    created_at=r[10],
                    language=r[11],
                    brand_id=str(r[12]),
                    cod_amount_inr=Decimal(str(r[13])),
                )
            )
        return result

    async def update_reconciled_write(
        self,
        row: UnresolvedWriteRow,
        *,
        status: str,
        error_code: str | None = None,
        escalate: bool = False,
        reply_template_key: str | None = None,
        reply_text: str | None = None,
        payment_link: str | None = None,
    ) -> None:
        async with short_tx(self._sf) as session:
            await session.execute(
                text(
                    """
                    UPDATE write_attempts
                    SET status = :st,
                        attempt_count = attempt_count + 1,
                        last_error_code = :err,
                        updated_at = now()
                    WHERE write_id = :wid
                    """
                ),
                {"wid": row.write_id, "st": status, "err": error_code},
            )
            if status == "SUCCEEDED":
                await self._apply_shipment_projection(
                    session,
                    tenant_scope=row.tenant_scope,
                    awb=row.awb,
                    action_type=row.action_type,
                    payload=row.payload,
                    payment_link=payment_link,
                )
            if status == "SUCCEEDED" and row.action_type != "opt_out":
                next_state = "RTO_CONFIRMED" if row.action_type == "rto" else "RESOLVED"
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET state = :st,
                            pending_action_type = NULL,
                            pending_action_enc = NULL,
                            last_message_preview_safe = COALESCE(:prev, last_message_preview_safe),
                            resolved_at = now(),
                            updated_at = now()
                        WHERE conversation_id = :cid
                        """
                    ),
                    {
                        "cid": row.conversation_id,
                        "st": next_state,
                        "prev": f"template:{reply_template_key}" if reply_template_key else None,
                    },
                )
                if reply_text and reply_template_key:
                    await session.execute(
                        text(
                            """
                            INSERT INTO messages (
                                conversation_id, direction, sender, template_id,
                                body_enc, body_preview_safe
                            ) VALUES (:cid, 'outbound', 'agent', :tid, :benc, :prev)
                            """
                        ),
                        {
                            "cid": row.conversation_id,
                            "tid": reply_template_key,
                            "benc": self._cipher.encrypt_text(reply_text),
                            "prev": f"template:{reply_template_key}",
                        },
                    )
            elif escalate:
                await session.execute(
                    text(
                        """
                        UPDATE conversations
                        SET state = 'ESCALATED_TO_OPS', updated_at = now()
                        WHERE conversation_id = :cid
                        """
                    ),
                    {"cid": row.conversation_id},
                )
            await session.execute(
                text(
                    """
                    INSERT INTO timeline_events (
                        tenant_scope, awb, conversation_id, event_type,
                        actor, metadata_redacted
                    ) VALUES (
                        :scope, :awb, :cid, :etype, 'system', CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "scope": row.tenant_scope,
                    "awb": row.awb,
                    "cid": row.conversation_id,
                    "etype": (
                        "WRITE_RECONCILED"
                        if status == "SUCCEEDED"
                        else ("WRITE_ESCALATED_EXHAUSTED" if escalate else "WRITE_RECONCILE_RETRY")
                    ),
                    "meta": json.dumps(
                        {"write_id": row.write_id, "action_type": row.action_type}
                    ),
                },
            )

    async def compute_metrics(
        self,
        *,
        is_eval: bool | None = False,
        brand_id: str | None = None,
        from_ts: datetime | None = None,
        to_ts: datetime | None = None,
    ) -> dict[str, Any]:
        """Exact hardened G1 unit-cost KPI query from DATABASE_SCHEMA.md §2.3."""
        async with short_tx(self._sf) as session:
            counts = (
                await session.execute(
                    text(
                        """
                        SELECT
                            COUNT(*) AS contacted,
                            COUNT(*) FILTER (
                                WHERE c.state IN ('RESOLVED','RTO_CONFIRMED')
                            ) AS resolved,
                            COUNT(*) FILTER (WHERE c.state = 'ESCALATED_TO_OPS') AS escalated,
                            COUNT(*) FILTER (WHERE c.state = 'OPTED_OUT') AS opted_out,
                            PERCENTILE_CONT(0.5) WITHIN GROUP (
                                ORDER BY EXTRACT(EPOCH FROM (c.resolved_at - c.created_at))
                            ) FILTER (WHERE c.resolved_at IS NOT NULL) AS median_sec
                        FROM conversations c
                        JOIN shipments s ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                        WHERE (
                            CAST(:is_eval AS boolean) IS NULL
                            OR c.is_eval = CAST(:is_eval AS boolean)
                        )
                          AND (
                            CAST(:brand_id AS text) IS NULL
                            OR s.brand_id = CAST(:brand_id AS text)
                        )
                          AND (
                            CAST(:from_ts AS timestamptz) IS NULL
                            OR c.created_at >= CAST(:from_ts AS timestamptz)
                        )
                          AND (
                            CAST(:to_ts AS timestamptz) IS NULL
                            OR c.created_at < CAST(:to_ts AS timestamptz)
                        )
                        """
                    ),
                    {
                        "is_eval": is_eval,
                        "brand_id": brand_id,
                        "from_ts": from_ts,
                        "to_ts": to_ts,
                    },
                )
            ).first()

            cost_row = (
                await session.execute(
                    text(
                        """
                        WITH latest_outcome AS (
                            SELECT DISTINCT ON (wa.tenant_scope, wa.awb)
                                   wa.tenant_scope, wa.awb, wa.action_type
                            FROM write_attempts wa
                            JOIN conversations c ON c.conversation_id = wa.conversation_id
                            JOIN shipments s
                              ON s.tenant_scope = wa.tenant_scope AND s.awb = wa.awb
                            WHERE wa.status = 'SUCCEEDED'
                              AND wa.action_type <> 'opt_out'
                              AND (
                                  CAST(:is_eval AS boolean) IS NULL
                                  OR c.is_eval = CAST(:is_eval AS boolean)
                              )
                              AND (
                                  CAST(:brand_id AS text) IS NULL
                                  OR s.brand_id = CAST(:brand_id AS text)
                              )
                              AND (
                                  CAST(:from_ts AS timestamptz) IS NULL
                                  OR wa.updated_at >= CAST(:from_ts AS timestamptz)
                              )
                              AND (
                                  CAST(:to_ts AS timestamptz) IS NULL
                                  OR wa.updated_at < CAST(:to_ts AS timestamptz)
                              )
                            ORDER BY wa.tenant_scope, wa.awb, wa.action_seq DESC
                        ),
                        rescued AS (
                            SELECT COUNT(*) FILTER (
                                WHERE action_type IN ('reattempt','address_update','prepaid')
                            ) AS rescued_count,
                            COUNT(*) FILTER (WHERE action_type = 'rto') AS rto_count
                            FROM latest_outcome
                        ),
                        spend AS (
                            SELECT COALESCE(SUM(cr.cost_inr), 0) AS total_inr
                            FROM cost_records cr
                            LEFT JOIN conversations c ON c.conversation_id = cr.conversation_id
                            LEFT JOIN shipments s
                              ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                            WHERE (
                                  CAST(:is_eval AS boolean) IS NULL
                                  OR cr.conversation_id IS NULL
                                  OR c.is_eval = CAST(:is_eval AS boolean)
                              )
                              AND (
                                  CAST(:brand_id AS text) IS NULL
                                  OR cr.conversation_id IS NULL
                                  OR s.brand_id = CAST(:brand_id AS text)
                              )
                              AND (
                                  CAST(:from_ts AS timestamptz) IS NULL
                                  OR cr.created_at >= CAST(:from_ts AS timestamptz)
                              )
                              AND (
                                  CAST(:to_ts AS timestamptz) IS NULL
                                  OR cr.created_at < CAST(:to_ts AS timestamptz)
                              )
                        )
                        SELECT spend.total_inr,
                               rescued.rescued_count,
                               rescued.rto_count,
                               CASE WHEN rescued.rescued_count = 0 THEN NULL
                                    ELSE ROUND(spend.total_inr / rescued.rescued_count, 4)
                               END AS cost_per_rescued_inr
                        FROM spend CROSS JOIN rescued
                        """
                    ),
                    {
                        "is_eval": is_eval,
                        "brand_id": brand_id,
                        "from_ts": from_ts,
                        "to_ts": to_ts,
                    },
                )
            ).first()

        contacted = int(counts[0] or 0) if counts else 0
        resolved = int(counts[1] or 0) if counts else 0
        escalated = int(counts[2] or 0) if counts else 0
        opted_out = int(counts[3] or 0) if counts else 0
        median_sec = round(float(counts[4])) if (counts and counts[4] is not None) else None

        total_inr = float(cost_row[0] or 0) if cost_row else 0.0
        rescued_count = int(cost_row[1] or 0) if cost_row else 0
        rto_count = int(cost_row[2] or 0) if cost_row else 0
        cpr = float(cost_row[3]) if (cost_row and cost_row[3] is not None) else None
        rescued_pct = round((rescued_count / contacted) * 100.0, 2) if contacted > 0 else 0.0

        return {
            "contacted": contacted,
            "resolved": resolved,
            "rescued_writeback": rescued_count,
            "confirmed_rto": rto_count,
            "delivered_verified": 0,
            "escalated": escalated,
            "opted_out": opted_out,
            "rescued_pct": rescued_pct,
            "median_time_to_resolve_seconds": median_sec,
            "total_cost_inr": round(total_inr, 4),
            "cost_per_rescued_inr": round(cpr, 4) if cpr is not None else None,
        }
