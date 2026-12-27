import { type FormEvent, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { ChatWindow, type ChatBubbleItem } from "../components/chat/ChatWindow";
import { BrandMark } from "../components/ui/BrandMark";
import { Button } from "../components/ui/Button";
import { ApiError, getChatMessages, sendChatMessage, startChatSession } from "../lib/api";

const TERMINAL_STATES = new Set([
  "RESOLVED",
  "RTO_CONFIRMED",
  "CLOSED_ABUSE",
  "OPTED_OUT",
  "ESCALATED_TO_OPS",
]);

const QUICK_REPLIES = [
  "Tomorrow morning",
  "Original address",
  "Pay online",
  "Return order",
];

export function ChatPage({ onNavigate }: { onNavigate: (path: string) => void }) {
  const [awb, setAwb] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [convId, setConvId] = useState<string | null>(null);
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatBubbleItem[]>([]);
  const [optedOut, setOptedOut] = useState(false);
  const [takeoverPaused, setTakeoverPaused] = useState(false);
  const [resolved, setResolved] = useState(false);
  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleStart(e: FormEvent) {
    e.preventDefault();
    if (!awb.trim() || !apiKey.trim() || starting) return;
    setStarting(true);
    setError(null);
    try {
      const res = await startChatSession(awb.trim(), apiKey.trim());
      setConvId(res.conversation_id);
      setSessionToken(res.session_token ?? null);
      if (res.suppressed || res.messages.length === 0) {
        setOptedOut(Boolean(res.suppressed));
        setTakeoverPaused(false);
        setMessages([]);
      } else if (res.session_token) {
        try {
          const hist = await getChatMessages(res.conversation_id, res.session_token);
          if (hist.messages.length > 0) {
            setMessages(
              hist.messages.map((m) => ({
                id: `h-${m.id}`,
                sender: m.sender === "customer" ? "customer" : "agent",
                text: m.text,
                createdAt: m.created_at,
              })),
            );
          } else {
            setMessages(
              res.messages.map((m, idx) => ({
                id: `open-${idx}-${Date.now()}`,
                sender: "agent",
                text: m.text,
                createdAt: new Date().toISOString(),
              })),
            );
          }
        } catch {
          setMessages(
            res.messages.map((m, idx) => ({
              id: `open-${idx}-${Date.now()}`,
              sender: "agent",
              text: m.text,
              createdAt: new Date().toISOString(),
            })),
          );
        }
      } else {
        setMessages(
          res.messages.map((m, idx) => ({
            id: `open-${idx}-${Date.now()}`,
            sender: "agent",
            text: m.text,
            createdAt: new Date().toISOString(),
          })),
        );
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setError(`${err.message} (ref: ${err.requestId || err.code})`);
      } else {
        setError("Could not start chat session. Check AWB and sandbox API key.");
      }
    } finally {
      setStarting(false);
    }
  }

  async function handleSend(text: string): Promise<boolean> {
    if (!convId || !sessionToken) return false;
    setSending(true);
    setError(null);
    const localId = `c-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const reqId = `chat_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

    setMessages((prev) => [
      ...prev,
      { id: localId, sender: "customer", text, createdAt: new Date().toISOString() },
    ]);

    try {
      const reply = await sendChatMessage(convId, sessionToken, text, reqId);
      if (reply.opted_out || reply.state === "OPTED_OUT") {
        setOptedOut(true);
        setTakeoverPaused(false);
        setResolved(true);
      } else if (reply.takeover_active) {
        setTakeoverPaused(true);
      } else if (reply.messages.length === 0) {
        // Fallback only when server omits state flags.
        setOptedOut(true);
        setResolved(true);
      } else {
        setTakeoverPaused(false);
        if (reply.state && TERMINAL_STATES.has(reply.state)) {
          setResolved(true);
        }
        setMessages((prev) => [
          ...prev,
          ...reply.messages.map((m, i) => ({
            id: `a-${Date.now()}-${i}`,
            sender: "agent" as const,
            text: m.text,
            createdAt: new Date().toISOString(),
          })),
        ]);
      }
      return true;
    } catch (err) {
      // Remove optimistic bubble so retrying the preserved draft never duplicates it (BUG-R7).
      setMessages((prev) => prev.filter((m) => m.id !== localId));
      if (err instanceof ApiError) {
        setError(`${err.message} (ref: ${err.requestId || err.code})`);
      } else {
        setError("Message failed to deliver. Please retry.");
      }
      return false;
    } finally {
      setSending(false);
    }
  }

  function handleReset() {
    setConvId(null);
    setSessionToken(null);
    setMessages([]);
    setOptedOut(false);
    setTakeoverPaused(false);
    setResolved(false);
    setError(null);
  }

  return (
    <div className="flex h-[100dvh] flex-col bg-canvas">
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-border-hairline bg-panel px-3 sm:px-5">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => onNavigate("/")}
            aria-label="Back to home"
            className="inline-flex size-9 items-center justify-center rounded-[6px] text-ink-secondary hover:bg-hover hover:text-ink"
          >
            <ArrowLeft className="size-4" aria-hidden="true" />
          </button>
          <BrandMark subtitle="Delivery Support" compact />
        </div>
        {convId ? (
          <div className="flex items-center gap-2">
            <span className="hidden font-mono text-[12px] text-ink-muted sm:inline tabular">
              {awb}
            </span>
            <Button size="sm" onClick={handleReset}>
              New chat
            </Button>
          </div>
        ) : (
          <Button size="sm" variant="ghost" onClick={() => onNavigate("/ops")}>
            Ops console
          </Button>
        )}
      </header>

      <main className="mx-auto flex min-h-0 w-full max-w-[480px] flex-1 flex-col sm:border-x sm:border-border-hairline">
        {!convId ? (
          <div className="flex flex-1 flex-col justify-center px-4 py-8">
            <form
              onSubmit={handleStart}
              className="flex flex-col gap-4 rounded-[12px] border border-border-hairline bg-panel p-5"
            >
              <div className="flex flex-col gap-1">
                <h1 className="text-[18px] font-semibold tracking-[-0.01em] text-ink">
                  Start COD rescue chat
                </h1>
                <p className="text-[13px] text-ink-secondary">
                  Enter a sandbox AWB and tenant API key. Keys stay encrypted on the server and are
                  never stored in browser storage.
                </p>
              </div>

              <label className="flex flex-col gap-1 text-[12px] font-medium text-ink-secondary">
                Shipment AWB
                <input
                  type="text"
                  required
                  value={awb}
                  onChange={(e) => setAwb(e.target.value)}
                  placeholder="DLV_..."
                  autoComplete="off"
                  className="h-11 rounded-[6px] border border-border-control bg-panel px-3 font-mono text-[16px] text-ink placeholder:text-ink-muted sm:h-10 sm:text-[14px]"
                />
              </label>

              <label className="flex flex-col gap-1 text-[12px] font-medium text-ink-secondary">
                TMS sandbox API key
                <input
                  type="password"
                  required
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="Bearer key for sandbox tenant"
                  autoComplete="off"
                  className="h-11 rounded-[6px] border border-border-control bg-panel px-3 text-[16px] text-ink placeholder:text-ink-muted sm:h-10 sm:text-[14px]"
                />
              </label>

              <Button type="submit" variant="primary" size="lg" pending={starting}>
                Start conversation
              </Button>

              <div
                className="min-h-[1lh] text-[12px] text-danger-fg"
                role={error ? "alert" : undefined}
              >
                {error ?? ""}
              </div>

              <details className="rounded-[8px] border border-border-hairline bg-canvas p-3 text-[12px] text-ink-secondary">
                <summary className="cursor-pointer font-medium text-ink select-none">
                  Need a sandbox AWB &amp; API key?
                </summary>
                <div className="mt-2 flex flex-col gap-2">
                  <p>
                    Create a disposable key and synthetic NDR against the Dellivery TMS sandbox:
                  </p>
                  <pre className="overflow-x-auto rounded-[6px] border border-border-hairline bg-panel p-2 font-mono text-[11px] leading-[1.45] text-ink">{`curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants \\
  -H "Content-Type: application/json" -d '{"name":"demo"}'

curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/ndr \\
  -H "Authorization: Bearer <API_KEY>" -H "Content-Type: application/json" \\
  -d '{"reason_code":"CUSTOMER_NOT_REACHABLE","language":"hi"}'`}</pre>
                </div>
              </details>
            </form>
          </div>
        ) : (
          <ChatWindow
            messages={messages}
            quickReplies={resolved || takeoverPaused ? [] : QUICK_REPLIES}
            optedOut={optedOut}
            takeoverPaused={takeoverPaused}
            pending={sending}
            error={error}
            onSend={handleSend}
          />
        )}
      </main>
    </div>
  );
}
