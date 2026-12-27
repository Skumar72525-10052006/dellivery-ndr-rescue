import { type FormEvent, useEffect, useRef, useState } from "react";
import { Ban, Send } from "lucide-react";
import {
  cn,
  detectDisplayLang,
  formatIstTime,
  isIndicText,
  splitWithBdiSegments,
} from "../../lib/utils";
import { Button } from "../ui/Button";

export interface ChatBubbleItem {
  id: string;
  sender: "agent" | "customer";
  text: string;
  createdAt: string;
}

interface ChatWindowProps {
  messages: ChatBubbleItem[];
  quickReplies: string[];
  optedOut: boolean;
  takeoverPaused?: boolean;
  pending: boolean;
  error: string | null;
  onSend: (text: string) => Promise<boolean>;
}

function IsolatedText({ text }: { text: string }) {
  const segments = splitWithBdiSegments(text);
  return (
    <>
      {segments.map((seg, i) =>
        seg.isLatinId ? (
          <bdi key={i} className="font-mono text-[0.92em] break-all">
            {seg.value}
          </bdi>
        ) : (
          <span key={i}>{seg.value}</span>
        ),
      )}
    </>
  );
}

export function ChatWindow({
  messages,
  quickReplies,
  optedOut,
  takeoverPaused = false,
  pending,
  error,
  onSend,
}: ChatWindowProps) {
  const [draft, setDraft] = useState("");
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, pending]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const cleaned = draft.trim();
    if (!cleaned || pending || optedOut) return;
    const ok = await onSend(cleaned);
    if (ok) setDraft("");
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-canvas">
      <div
        role="log"
        aria-live="polite"
        aria-label="Delivery support conversation"
        className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 py-4"
      >
        {messages.map((msg) => {
          const isCust = msg.sender === "customer";
          const lang = detectDisplayLang(msg.text);
          const indic = isIndicText(msg.text);
          return (
            <div
              key={msg.id}
              className={cn(
                "bubble-enter flex flex-col gap-1",
                isCust ? "items-end" : "items-start",
              )}
            >
              <div
                lang={lang}
                className={cn(
                  "max-w-[85%] rounded-[12px] px-3.5 py-2.5 text-[15px] break-words sm:max-w-[78%]",
                  indic ? "indic-text" : "leading-[1.5]",
                  isCust
                    ? "rounded-br-[4px] bg-chat-out text-panel"
                    : "rounded-bl-[4px] border border-border-hairline bg-panel text-ink",
                )}
              >
                <IsolatedText text={msg.text} />
              </div>
              <span className="px-1 font-mono text-[11px] text-ink-muted tabular">
                {formatIstTime(msg.createdAt)} IST
              </span>
            </div>
          );
        })}

        {pending ? (
          <div className="flex items-start">
            <div className="rounded-[12px] rounded-bl-[4px] border border-border-hairline bg-panel px-3.5 py-2.5 text-[13px] text-ink-muted">
              Updating delivery system...
            </div>
          </div>
        ) : null}
        <div ref={endRef} />
      </div>

      {optedOut ? (
        <div className="flex items-center gap-2 border-t border-border-hairline bg-danger-bg px-4 py-3 text-[13px] font-medium text-danger-fg pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          <Ban className="size-4 shrink-0" aria-hidden="true" />
          You have opted out (STOP). No further messages will be sent.
        </div>
      ) : (
        <div className="border-t border-border-hairline bg-panel px-3 pt-2.5 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
          {takeoverPaused ? (
            <div className="mb-2 rounded-[6px] border border-info-fg/20 bg-info-bg px-3 py-2 text-[12px] text-info-fg">
              A support specialist has joined this chat. Your message has been queued for them.
            </div>
          ) : null}
          {quickReplies.length > 0 ? (
            <div className="mb-2 flex gap-1.5 overflow-x-auto pb-1">
              {quickReplies.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  disabled={pending}
                  onClick={() => void onSend(chip)}
                  className="btn-press h-9 shrink-0 rounded-[6px] border border-border-control bg-panel px-3 text-[12px] font-medium text-ink whitespace-nowrap hover:bg-hover sm:h-8"
                >
                  {chip}
                </button>
              ))}
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="flex items-center gap-2">
            <input
              type="text"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Reply in English, Hinglish, Hindi, or Tamil"
              aria-label="Message"
              className="h-11 min-w-0 flex-1 rounded-[6px] border border-border-control bg-panel px-3 text-[16px] text-ink placeholder:text-ink-muted"
            />
            <Button
              type="submit"
              variant="primary"
              size="lg"
              aria-label="Send message"
              pending={pending}
              disabled={!draft.trim()}
              className="min-w-[84px]"
            >
              <Send className="size-4 shrink-0" aria-hidden="true" />
              Send
            </Button>
          </form>
          <div
            className="mt-1 min-h-[1lh] text-[12px] text-danger-fg"
            role={error ? "alert" : undefined}
          >
            {error ?? ""}
          </div>
        </div>
      )}
    </div>
  );
}
