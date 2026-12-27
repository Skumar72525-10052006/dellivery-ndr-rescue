import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, LogOut, RefreshCw, ShieldCheck } from "lucide-react";
import { FilterBar } from "../components/ops/FilterBar";
import { KpiStrip } from "../components/ops/KpiStrip";
import { OpsComposer } from "../components/ops/OpsComposer";
import { QueueList } from "../components/ops/QueueList";
import { RescueRibbon } from "../components/ops/RescueRibbon";
import { RulesEvalDrawer } from "../components/ops/RulesEvalDrawer";
import { TakeoverBar } from "../components/ops/TakeoverBar";
import { TimelineView } from "../components/ops/TimelineView";
import { BrandMark } from "../components/ui/BrandMark";
import { Button } from "../components/ui/Button";
import { LanguageTag } from "../components/ui/LanguageTag";
import { StatusBadge } from "../components/ui/StatusBadge";
import {
  ApiError,
  type BrandConfigSummary,
  getOpsBrands,
  getOpsConversationDetail,
  getOpsMetrics,
  listOpsConversations,
  type OpsConversationDetail,
  type OpsConversationItem,
  type OpsFilterParams,
  type OpsMetrics,
  sendOpsManualMessage,
  setOpsTakeover,
} from "../lib/api";
import { formatIstTime, formatReasonLabel } from "../lib/utils";

const SESSION_KEY = "ndr_ops_token_session";

function readInitialFilters(): OpsFilterParams {
  const qs = new URLSearchParams(window.location.search);
  return {
    status: qs.get("status") || undefined,
    reason_code: qs.get("reason") || undefined,
    language: qs.get("lang") || undefined,
    brand: qs.get("brand") || undefined,
    escalated: qs.get("escalated") === "true" || undefined,
    takeover_active: qs.get("takeover") === "true" || undefined,
    include_eval: qs.get("include_eval") === "true" || undefined,
    limit: 50,
  };
}

function writeFiltersToUrl(filters: OpsFilterParams): void {
  const qs = new URLSearchParams();
  if (filters.status) qs.set("status", filters.status);
  if (filters.reason_code) qs.set("reason", filters.reason_code);
  if (filters.language) qs.set("lang", filters.language);
  if (filters.brand) qs.set("brand", filters.brand);
  if (filters.escalated) qs.set("escalated", "true");
  if (filters.takeover_active) qs.set("takeover", "true");
  if (filters.include_eval) qs.set("include_eval", "true");
  const next = qs.toString() ? `${window.location.pathname}?${qs.toString()}` : window.location.pathname;
  window.history.replaceState({}, "", next);
}

export function OpsPage({ onNavigate }: { onNavigate: (path: string) => void }) {
  const [token, setToken] = useState<string>(() => sessionStorage.getItem(SESSION_KEY) ?? "");
  const [tokenInput, setTokenInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);

  const [filters, setFilters] = useState<OpsFilterParams>(() => readInitialFilters());
  const [days, setDays] = useState<number>(30);
  const [brands, setBrands] = useState<BrandConfigSummary[]>([]);
  const [items, setItems] = useState<OpsConversationItem[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mobileShowDetail, setMobileShowDetail] = useState(false);

  const [detail, setDetail] = useState<OpsConversationDetail | null>(null);
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingMetrics, setLoadingMetrics] = useState(false);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [takeoverPending, setTakeoverPending] = useState(false);
  const [sendPending, setSendPending] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const refreshAbortRef = useRef<AbortController | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);

  const refreshAll = useCallback(
    async (activeToken: string, activeFilters: OpsFilterParams, activeDays: number) => {
      if (!activeToken) return;
      refreshAbortRef.current?.abort();
      const ctrl = new AbortController();
      refreshAbortRef.current = ctrl;

      setLoadingList(true);
      setLoadingMetrics(true);
      setListError(null);
      setMetricsError(null);

      const [listRes, metricsRes] = await Promise.allSettled([
        listOpsConversations(activeToken, activeFilters, ctrl.signal),
        getOpsMetrics(
          activeToken,
          {
            include_eval: activeFilters.include_eval,
            brand: activeFilters.brand,
            days: activeDays,
          },
          ctrl.signal,
        ),
      ]);
      if (ctrl.signal.aborted) return;

      if (listRes.status === "fulfilled") {
        setItems(listRes.value.data);
        setNextCursor(listRes.value.next_cursor);
        setSelectedId((prev) => {
          if (prev && !listRes.value.data.some((row) => row.conversation_id === prev)) {
            setDetail(null);
            return null;
          }
          return prev;
        });
      } else {
        const err = listRes.reason;
        if (err instanceof ApiError && err.status === 401) {
          sessionStorage.removeItem(SESSION_KEY);
          setToken("");
          setAuthError("Invalid ops admin token.");
        } else {
          setListError(err instanceof Error ? err.message : "Could not load queue.");
        }
      }

      if (metricsRes.status === "fulfilled") {
        setMetrics(metricsRes.value);
      } else {
        const err = metricsRes.reason;
        setMetricsError(err instanceof Error ? err.message : "Could not load metrics.");
      }

      setLoadingList(false);
      setLoadingMetrics(false);
    },
    [],
  );

  const loadDetail = useCallback(
    async (activeToken: string, conversationId: string) => {
      detailAbortRef.current?.abort();
      const ctrl = new AbortController();
      detailAbortRef.current = ctrl;
      try {
        const data = await getOpsConversationDetail(activeToken, conversationId, ctrl.signal);
        if (ctrl.signal.aborted) return;
        setDetail(data);
        setActionError(null);
      } catch (err) {
        if (ctrl.signal.aborted) return;
        setActionError(err instanceof Error ? err.message : "Could not load shipment detail.");
      }
    },
    [],
  );

  useEffect(() => {
    if (!token) return;
    const ctrl = new AbortController();
    getOpsBrands(token, ctrl.signal)
      .then((res) => {
        if (!ctrl.signal.aborted) setBrands(res.brands);
      })
      .catch(() => {
        // Keep safe fallback ("All brands") if brands endpoint is unreachable.
      });
    return () => ctrl.abort();
  }, [token]);

  useEffect(() => {
    if (!token) return;
    writeFiltersToUrl(filters);
    void refreshAll(token, filters, days);
  }, [token, filters, days, refreshAll]);

  useEffect(() => {
    if (!token || !selectedId) return;
    void loadDetail(token, selectedId);
  }, [token, selectedId, loadDetail]);

  // Pause polling when tab is hidden (core-web-vitals / INP best practice).
  useEffect(() => {
    if (!token) return;
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshAll(token, filters, days);
      }
    }, 30_000);
    return () => window.clearInterval(id);
  }, [token, filters, days, refreshAll]);

  function handleSignIn(e: FormEvent) {
    e.preventDefault();
    const cleaned = tokenInput.trim();
    if (!cleaned) return;
    setAuthError(null);
    sessionStorage.setItem(SESSION_KEY, cleaned);
    setToken(cleaned);
    setTokenInput("");
  }

  async function handleLoadMore() {
    if (!token || !nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const page = await listOpsConversations(token, { ...filters, cursor: nextCursor });
      setItems((prev) => {
        const seen = new Set(prev.map((x) => x.conversation_id));
        return [...prev, ...page.data.filter((x) => !seen.has(x.conversation_id))];
      });
      setNextCursor(page.next_cursor);
    } catch (err) {
      setListError(err instanceof Error ? err.message : "Could not load more rows.");
    } finally {
      setLoadingMore(false);
    }
  }

  function handleSignOut() {
    refreshAbortRef.current?.abort();
    detailAbortRef.current?.abort();
    sessionStorage.removeItem(SESSION_KEY);
    setToken("");
    setBrands([]);
    setItems([]);
    setNextCursor(null);
    setDetail(null);
    setSelectedId(null);
    setMetrics(null);
  }

  function handleSelect(id: string) {
    setSelectedId(id);
    setMobileShowDetail(true);
    setActionError(null);
  }

  async function handleToggleTakeover(nextActive: boolean) {
    if (!detail || !token) return;
    setTakeoverPending(true);
    setActionError(null);
    try {
      await setOpsTakeover(
        token,
        detail.conversation.conversation_id,
        nextActive,
        detail.conversation.updated_at,
      );
      await Promise.all([
        loadDetail(token, detail.conversation.conversation_id),
        refreshAll(token, filters, days),
      ]);
    } catch (err) {
      if (err instanceof ApiError) {
        setActionError(`${err.message} (ref: ${err.requestId || err.code})`);
      } else {
        setActionError("Could not update takeover status.");
      }
    } finally {
      setTakeoverPending(false);
    }
  }

  async function handleSendManual(text: string): Promise<boolean> {
    if (!detail || !token) return false;
    setSendPending(true);
    setActionError(null);
    try {
      await sendOpsManualMessage(token, detail.conversation.conversation_id, text);
      await Promise.all([
        loadDetail(token, detail.conversation.conversation_id),
        refreshAll(token, filters, days),
      ]);
      return true;
    } catch (err) {
      if (err instanceof ApiError) {
        setActionError(`${err.message} (ref: ${err.requestId || err.code})`);
      } else {
        setActionError("Could not send reply.");
      }
      return false;
    } finally {
      setSendPending(false);
    }
  }

  const hasActiveFilters = Boolean(
    filters.status ||
      filters.reason_code ||
      filters.language ||
      filters.brand ||
      filters.escalated ||
      filters.takeover_active,
  );

  if (!token) {
    return (
      <main className="flex min-h-[100dvh] flex-col items-center justify-center bg-canvas px-4">
        <form
          onSubmit={handleSignIn}
          className="flex w-full max-w-sm flex-col gap-4 rounded-[12px] border border-border-hairline bg-panel p-6"
        >
          <BrandMark subtitle="NDR Desk" />
          <div className="flex flex-col gap-1">
            <h1 className="text-[18px] font-semibold text-ink">Sign in to Ops Console</h1>
            <p className="text-[12px] text-ink-secondary">
              Stored in memory/sessionStorage only. Never persisted to localStorage.
            </p>
          </div>
          <label className="flex flex-col gap-1 text-[12px] font-medium text-ink-secondary">
            Admin token
            <input
              type="password"
              required
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="OPS_ADMIN_TOKEN"
              autoComplete="off"
              className="h-10 rounded-[6px] border border-border-control bg-panel px-3 text-[16px] text-ink sm:text-[14px]"
            />
          </label>
          <Button type="submit" variant="primary" size="lg">
            Continue
          </Button>
          <div
            className="min-h-[1lh] text-[12px] text-danger-fg"
            role={authError ? "alert" : undefined}
          >
            {authError ?? ""}
          </div>
          <button
            type="button"
            onClick={() => onNavigate("/")}
            className="text-start text-[12px] text-ink-muted hover:text-ink"
          >
            Back to home
          </button>
        </form>
      </main>
    );
  }

  return (
    <div className="flex min-h-[100dvh] flex-col bg-canvas">
      <header className="flex min-h-14 shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-hairline bg-panel px-3 py-2 sm:px-5">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => onNavigate("/")}
            className="rounded-[6px] p-1 hover:bg-hover"
            aria-label="Go to home"
          >
            <BrandMark subtitle="NDR Desk" compact />
          </button>
          <span className="hidden rounded-[4px] border border-border-hairline bg-recessed px-2 py-0.5 font-mono text-[11px] font-medium text-ink-secondary sm:inline">
            {filters.include_eval ? "LIVE + EVAL" : "LIVE"}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="brand-select">
            Brand filter
          </label>
          <select
            id="brand-select"
            value={filters.brand ?? ""}
            onChange={(e) => setFilters({ ...filters, brand: e.target.value || undefined })}
            className="h-9 rounded-[6px] border border-border-control bg-panel px-2 text-[12px] font-medium text-ink"
          >
            <option value="">All brands</option>
            {brands.length > 0 ? (
              brands.map((b) => (
                <option key={b.brand_id} value={b.brand_id}>
                  {b.display_name}
                </option>
              ))
            ) : (
              <>
                <option value="default">Dellivery Partner</option>
                <option value="kora_craft">Kora Craft</option>
                <option value="metro_essentials">Metro Essentials</option>
              </>
            )}
          </select>
          <label className="sr-only" htmlFor="range-select">
            Metrics window
          </label>
          <select
            id="range-select"
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="h-9 rounded-[6px] border border-border-control bg-panel px-2 text-[12px] font-medium text-ink"
          >
            <option value={7}>Last 7d</option>
            <option value={30}>Last 30d</option>
            <option value={90}>Last 90d</option>
          </select>
          <Button
            size="md"
            variant="secondary"
            aria-label="Open brand rules and eval snapshot"
            onClick={() => setDrawerOpen(true)}
          >
            <ShieldCheck className="size-3.5" aria-hidden="true" />
            <span>Rules &amp; Eval</span>
          </Button>
          <Button
            size="md"
            variant="secondary"
            aria-label="Refresh queue and metrics"
            onClick={() => void refreshAll(token, filters, days)}
          >
            <RefreshCw className="size-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Refresh</span>
          </Button>
          <Button size="md" variant="ghost" onClick={handleSignOut}>
            <LogOut className="size-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Sign out</span>
          </Button>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-[1520px] flex-1 flex-col gap-3 p-3 sm:p-4">
        <KpiStrip metrics={metrics} loading={loadingMetrics} error={metricsError} />

        {listError ? (
          <div
            role="alert"
            className="rounded-[8px] border border-danger-fg/25 bg-danger-bg px-4 py-2.5 text-[13px] text-danger-fg"
          >
            {listError}
          </div>
        ) : null}

        <div className="grid min-h-[540px] flex-1 grid-cols-1 overflow-hidden rounded-[10px] border border-border-hairline bg-panel lg:grid-cols-[360px_1fr]">
          {/* Queue pane */}
          <aside
            className={`flex flex-col border-border-hairline lg:border-r ${
              mobileShowDetail ? "hidden lg:flex" : "flex"
            }`}
          >
            <FilterBar
              filters={filters}
              onChange={(next) => setFilters(next)}
              onReset={() => setFilters({ limit: 50 })}
            />
            <div className="flex-1 overflow-y-auto">
              <QueueList
                items={items}
                selectedId={selectedId}
                loading={loadingList}
                hasActiveFilters={hasActiveFilters}
                onSelect={handleSelect}
                onResetFilters={() => setFilters({ limit: 50 })}
              />
              {nextCursor ? (
                <div className="border-t border-border-hairline p-2.5 text-center">
                  <Button size="sm" variant="secondary" pending={loadingMore} onClick={() => void handleLoadMore()}>
                    Load more
                  </Button>
                </div>
              ) : null}
            </div>
          </aside>

          {/* Detail pane */}
          <section
            aria-label="Shipment rescue detail"
            className={`flex min-w-0 flex-col bg-panel ${
              mobileShowDetail ? "flex" : "hidden lg:flex"
            }`}
          >
            {!detail ? (
              <div className="flex flex-1 flex-col items-center justify-center gap-2 px-6 py-12 text-center">
                <p className="text-[14px] font-medium text-ink">Select a conversation</p>
                <p className="text-[13px] text-ink-muted">
                  Use j/k or Arrow keys to triage queue rows instantly.
                </p>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-hairline px-4 py-3">
                  <div className="flex min-w-0 flex-col gap-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setMobileShowDetail(false)}
                        className="inline-flex h-8 items-center gap-1 rounded-[6px] border border-border-hairline px-2 text-[12px] text-ink-secondary lg:hidden"
                      >
                        <ArrowLeft className="size-3.5" aria-hidden="true" />
                        Queue
                      </button>
                      <h2 className="font-mono text-[16px] font-semibold text-ink tabular">
                        {detail.shipment.awb}
                      </h2>
                      <StatusBadge state={detail.conversation.state} size="sm" />
                      <LanguageTag lang={detail.conversation.language} />
                    </div>
                    <p className="text-[12px] text-ink-secondary tabular">
                      {detail.shipment.brand} · {formatReasonLabel(detail.conversation.reason_code)}{" "}
                      · {detail.shipment.city} ({detail.shipment.pincode}) ·{" "}
                      {detail.shipment.masked_phone} · ₹{detail.shipment.cod_amount_inr}{" "}
                      {detail.shipment.payment_mode}
                    </p>
                  </div>
                  <TakeoverBar
                    active={detail.conversation.takeover_active}
                    optedOut={detail.conversation.opted_out}
                    pending={takeoverPending}
                    onToggle={(next) => void handleToggleTakeover(next)}
                  />
                </div>

                <RescueRibbon detail={detail} />

                <div className="flex flex-1 flex-col gap-5 overflow-y-auto px-4 py-4">
                  <section aria-label="Safe transcript preview">
                    <h3 className="mb-2 text-[13px] font-semibold text-ink">
                      Transcript (PII-redacted previews)
                    </h3>
                    <div className="flex flex-col gap-2">
                      {detail.messages.map((m) => (
                        <div
                          key={m.id}
                          className="flex items-start justify-between gap-3 rounded-[6px] border border-border-hairline bg-canvas px-3 py-2 text-[12px]"
                        >
                          <div className="flex flex-col gap-0.5">
                            <span className="font-mono text-[11px] font-medium text-ink-secondary">
                              {m.sender}
                            </span>
                            <span className="text-ink">{m.preview}</span>
                          </div>
                          <span className="shrink-0 font-mono text-[11px] text-ink-muted tabular">
                            {formatIstTime(m.created_at)} IST
                          </span>
                        </div>
                      ))}
                    </div>
                  </section>

                  <section aria-label="TMS write attempts">
                    <h3 className="mb-2 text-[13px] font-semibold text-ink">
                      TMS write-backs &amp; schedule
                    </h3>
                    <div className="mb-2 flex flex-wrap gap-2 text-[11px] font-mono text-ink-secondary">
                      <span className="rounded-[4px] border border-border-hairline bg-canvas px-2 py-1">
                        status: {detail.shipment.tms_status}
                      </span>
                      {detail.shipment.next_attempt_date ? (
                        <span className="rounded-[4px] border border-rescued-fg/20 bg-rescued-bg px-2 py-1 text-rescued-fg">
                          next: {detail.shipment.next_attempt_date}{" "}
                          {detail.shipment.next_attempt_slot ?? ""}
                        </span>
                      ) : null}
                      {detail.shipment.payment_link_sent ? (
                        <span className="rounded-[4px] border border-info-fg/20 bg-info-bg px-2 py-1 text-info-fg">
                          payment link sent
                        </span>
                      ) : null}
                    </div>
                    {detail.write_attempts.length === 0 ? (
                      <p className="text-[12px] text-ink-muted">No TMS writes queued yet.</p>
                    ) : (
                      <div className="overflow-x-auto rounded-[8px] border border-border-hairline bg-panel">
                        <table className="w-full border-collapse text-start text-[12px]">
                          <thead>
                            <tr className="border-b border-border-hairline bg-recessed text-ink-secondary">
                              <th scope="col" className="px-3 py-1.5 text-start font-medium">
                                Seq
                              </th>
                              <th scope="col" className="px-3 py-1.5 text-start font-medium">
                                Action
                              </th>
                              <th scope="col" className="px-3 py-1.5 text-start font-medium">
                                Status
                              </th>
                              <th scope="col" className="px-3 py-1.5 text-start font-medium">
                                Tries
                              </th>
                              <th scope="col" className="px-3 py-1.5 text-start font-medium">
                                Error
                              </th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-border-hairline font-mono text-[11px] tabular">
                            {detail.write_attempts.map((w) => (
                              <tr key={w.write_id}>
                                <td className="px-3 py-1.5 text-ink">#{w.action_seq}</td>
                                <td className="px-3 py-1.5 text-ink">{w.action_type}</td>
                                <td className="px-3 py-1.5">
                                  <StatusBadge state={w.status} size="sm" />
                                </td>
                                <td className="px-3 py-1.5 text-ink-secondary">{w.attempt_count}</td>
                                <td className="px-3 py-1.5 text-ink-muted">
                                  {w.last_error_code ?? "—"}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </section>

                  <section aria-label="Append-only timeline">
                    <h3 className="mb-2 text-[13px] font-semibold text-ink">
                      Audit timeline (append-only)
                    </h3>
                    <TimelineView events={detail.timeline} />
                  </section>
                </div>

                <OpsComposer
                  key={detail.conversation.conversation_id}
                  takeoverActive={detail.conversation.takeover_active}
                  optedOut={detail.conversation.opted_out}
                  pending={sendPending}
                  error={actionError}
                  onSend={handleSendManual}
                />
              </>
            )}
          </section>
        </div>
      </main>
      <RulesEvalDrawer open={drawerOpen} token={token} onClose={() => setDrawerOpen(false)} />
    </div>
  );
}
