import { type FormEvent, useState } from "react";
import { Ban, Send } from "lucide-react";
import { Button } from "../ui/Button";

interface OpsComposerProps {
  takeoverActive: boolean;
  optedOut: boolean;
  pending: boolean;
  error: string | null;
  onSend: (text: string) => Promise<boolean>;
}

export function OpsComposer({
  takeoverActive,
  optedOut,
  pending,
  error,
  onSend,
}: OpsComposerProps) {
  const [draft, setDraft] = useState("");

  if (optedOut) {
    return (
      <div className="flex items-center gap-2 border-t border-border-hairline bg-danger-bg px-4 py-3 text-[13px] font-medium text-danger-fg">
        <Ban className="size-4 shrink-0" aria-hidden="true" />
        Customer opted out (STOP). Outbound messaging is permanently blocked.
      </div>
    );
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const text = draft.trim();
    if (!text || !takeoverActive || pending) return;
    const ok = await onSend(text);
    if (ok) setDraft(""); // keeps draft intact on error (trap/field-keeps-input)!
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="flex flex-col gap-1.5 border-t border-border-hairline bg-panel px-4 py-3"
    >
      <div className="flex items-center gap-2">
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          disabled={!takeoverActive}
          placeholder={
            takeoverActive
              ? "Write a manual reply to customer..."
              : "Click Take over chat to send manual replies"
          }
          aria-label="Manual ops reply"
          className="h-10 min-w-0 flex-1 rounded-[6px] border border-border-control bg-panel px-3 text-[16px] text-ink placeholder:text-ink-muted disabled:bg-recessed disabled:text-ink-muted sm:text-[14px]"
        />
        <Button
          type="submit"
          variant="primary"
          disabled={!takeoverActive || !draft.trim()}
          pending={pending}
          className="h-10 min-w-[84px]"
        >
          <Send className="size-3.5 shrink-0" aria-hidden="true" />
          Send
        </Button>
      </div>
      <div className="min-h-[1lh] text-[12px] text-danger-fg" role={error ? "alert" : undefined}>
        {error ?? ""}
      </div>
    </form>
  );
}
