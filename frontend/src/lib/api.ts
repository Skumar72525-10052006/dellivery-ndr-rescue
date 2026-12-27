export interface ApiErrorPayload {
  code: string;
  message: string;
  details: Record<string, unknown>;
  request_id: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string;

  constructor(status: number, code: string, message: string, requestId: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export interface OpsConversationItem {
  conversation_id: string;
  awb: string;
  brand: string;
  reason_code: string;
  language: "en" | "hi" | "hinglish" | "ta";
  state: string;
  takeover_active: boolean;
  opted_out: boolean;
  city: string;
  masked_phone: string;
  last_message_preview: string;
  updated_at: string;
}

export interface OpsMessageItem {
  id: number;
  direction: "inbound" | "outbound";
  sender: "customer" | "agent" | "ops";
  template_id: string | null;
  preview: string;
  created_at: string;
}

export interface WriteAttemptItem {
  write_id: number;
  action_seq: number;
  action_type: string;
  status: string;
  attempt_count: number;
  last_error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface TimelineEventItem {
  event_id: number;
  event_type: string;
  actor: string;
  metadata: Record<string, unknown>;
  occurred_at: string;
}

export interface OpsConversationDetail {
  conversation: {
    conversation_id: string;
    awb: string;
    reason_code: string;
    language: "en" | "hi" | "hinglish" | "ta";
    state: string;
    takeover_active: boolean;
    opted_out: boolean;
    is_eval: boolean;
    confirmed_action_seq: number;
    created_at: string;
    updated_at: string;
  };
  shipment: {
    awb: string;
    brand: string;
    city: string;
    pincode: string;
    masked_phone: string;
    tms_status: string;
    payment_mode: string;
    cod_amount_inr: number;
    next_attempt_date: string | null;
    next_attempt_slot: string | null;
    payment_link_sent: boolean;
  };
  messages: OpsMessageItem[];
  write_attempts: WriteAttemptItem[];
  timeline: TimelineEventItem[];
}

export interface OpsMetrics {
  contacted: number;
  resolved: number;
  rescued_writeback: number;
  confirmed_rto: number;
  delivered_verified: number;
  escalated: number;
  opted_out: number;
  rescued_pct: number;
  median_time_to_resolve_seconds: number | null;
  total_cost_inr: number;
  cost_per_rescued_inr: number | null;
}

export interface OpsFilterParams {
  status?: string;
  reason_code?: string;
  brand?: string;
  language?: string;
  escalated?: boolean;
  takeover_active?: boolean;
  include_eval?: boolean;
  cursor?: string;
  limit?: number;
}

export interface ChatReplyPayload {
  messages: Array<{ text: string }>;
  opted_out?: boolean;
  takeover_active?: boolean;
  state?: string;
}

export interface ChatHistoryMessage {
  id: number;
  direction: "inbound" | "outbound";
  sender: "customer" | "agent" | "ops";
  text: string;
  created_at: string;
}

export interface ChatSessionCreated {
  conversation_id: string;
  session_token?: string;
  messages: Array<{ text: string }>;
  suppressed?: boolean;
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  token?: string,
): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(path, { ...init, headers });
  const reqIdHeader = response.headers.get("X-Request-Id") ?? "";

  if (!response.ok) {
    let code = `http_${response.status}`;
    let message = `Request failed (${response.status}).`;
    let requestId = reqIdHeader;
    try {
      const errBody = (await response.json()) as Partial<ApiErrorPayload>;
      if (errBody.code) code = errBody.code;
      if (errBody.message) message = errBody.message;
      if (errBody.request_id) requestId = errBody.request_id;
    } catch {
      // Keep safe fallback error message.
    }
    throw new ApiError(response.status, code, message, requestId);
  }
  return (await response.json()) as T;
}

export async function listOpsConversations(
  token: string,
  filters: OpsFilterParams,
  signal?: AbortSignal,
): Promise<{ data: OpsConversationItem[]; next_cursor: string | null }> {
  const qs = new URLSearchParams();
  if (filters.status) qs.set("status", filters.status);
  if (filters.reason_code) qs.set("reason_code", filters.reason_code);
  if (filters.brand) qs.set("brand", filters.brand);
  if (filters.language) qs.set("language", filters.language);
  if (filters.escalated) qs.set("escalated", "true");
  if (filters.takeover_active) qs.set("takeover_active", "true");
  if (filters.include_eval) qs.set("include_eval", "true");
  if (filters.cursor) qs.set("cursor", filters.cursor);
  qs.set("limit", String(filters.limit ?? 50));
  return requestJson(`/api/ops/conversations?${qs.toString()}`, { signal }, token);
}

export async function getOpsConversationDetail(
  token: string,
  conversationId: string,
  signal?: AbortSignal,
): Promise<OpsConversationDetail> {
  return requestJson(`/api/ops/conversations/${encodeURIComponent(conversationId)}`, { signal }, token);
}

export async function setOpsTakeover(
  token: string,
  conversationId: string,
  active: boolean,
  expectedUpdatedAt?: string,
): Promise<{ conversation_id: string; takeover_active: boolean; updated_at: string }> {
  return requestJson(
    `/api/ops/conversations/${encodeURIComponent(conversationId)}/takeover`,
    {
      method: "POST",
      body: JSON.stringify({
        active,
        note: active ? "Human desk takeover" : "Returned to automation",
        expected_updated_at: expectedUpdatedAt ?? null,
      }),
    },
    token,
  );
}

export async function sendOpsManualMessage(
  token: string,
  conversationId: string,
  text: string,
): Promise<{ message_id: number; sender: string; created_at: string }> {
  return requestJson(
    `/api/ops/conversations/${encodeURIComponent(conversationId)}/messages`,
    {
      method: "POST",
      body: JSON.stringify({ text }),
    },
    token,
  );
}

export async function getOpsMetrics(
  token: string,
  params: { include_eval?: boolean; brand?: string; days?: number },
  signal?: AbortSignal,
): Promise<OpsMetrics> {
  const qs = new URLSearchParams();
  if (params.include_eval) qs.set("include_eval", "true");
  if (params.brand) qs.set("brand", params.brand);
  if (params.days) {
    const toDate = new Date();
    const fromDate = new Date(toDate.getTime() - params.days * 86_400_000);
    qs.set("from", fromDate.toISOString());
    qs.set("to", toDate.toISOString());
  }
  return requestJson(`/api/ops/metrics?${qs.toString()}`, { signal }, token);
}

export interface BrandConfigSummary {
  brand_id: string;
  display_name: string;
  tone: string;
  allowed_actions: string[];
  languages: string[];
  reminder_hours: number;
}

export interface OpsBrandsResponse {
  brands: BrandConfigSummary[];
  locked_safety_invariants: string[];
}

export interface EvalSummaryResponse {
  available: boolean;
  report: {
    rule_version: string;
    dataset_total: number;
    correct: number;
    accuracy: number;
    rescued_writebacks: number;
    total_cost_inr: number;
    cost_per_rescued_inr: number | null;
    cost_ceiling_inr: number;
    within_cost_ceiling: boolean;
    latency_p50_ms: number | null;
    latency_p95_ms: number | null;
    by_language: Record<string, { ok: number; n: number; acc: number }>;
    by_action: Record<string, { ok: number; n: number; acc: number }>;
    must_reject_pincode: { ok: number; n: number };
  } | null;
}

export async function getOpsBrands(
  token: string,
  signal?: AbortSignal,
): Promise<OpsBrandsResponse> {
  return requestJson("/api/ops/brands", { signal }, token);
}

export async function getOpsEvalSummary(
  token: string,
  signal?: AbortSignal,
): Promise<EvalSummaryResponse> {
  return requestJson("/api/ops/eval-summary", { signal }, token);
}

export async function getChatMessages(
  conversationId: string,
  sessionToken: string,
): Promise<{ messages: ChatHistoryMessage[] }> {
  return requestJson(
    `/api/chat/sessions/${encodeURIComponent(conversationId)}/messages`,
    {},
    sessionToken,
  );
}

export async function startChatSession(
  awb: string,
  tmsApiKey: string,
): Promise<ChatSessionCreated> {
  return requestJson("/api/chat/sessions", {
    method: "POST",
    body: JSON.stringify({ awb, tms_api_key: tmsApiKey }),
  });
}

export async function sendChatMessage(
  conversationId: string,
  sessionToken: string,
  text: string,
  requestId: string,
): Promise<ChatReplyPayload> {
  return requestJson(
    `/api/chat/sessions/${encodeURIComponent(conversationId)}/messages`,
    {
      method: "POST",
      headers: { "X-Request-Id": requestId },
      body: JSON.stringify({ text }),
    },
    sessionToken,
  );
}
