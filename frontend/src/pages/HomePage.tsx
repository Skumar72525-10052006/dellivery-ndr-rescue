import { ArrowRight, Headphones, MessageSquare } from "lucide-react";
import { BrandMark } from "../components/ui/BrandMark";

export function HomePage({ onNavigate }: { onNavigate: (path: string) => void }) {
  return (
    <main className="flex min-h-[100dvh] flex-col items-center justify-center bg-canvas px-4 py-12">
      <div className="flex w-full max-w-lg flex-col gap-6 rounded-[12px] border border-border-hairline bg-panel p-6 sm:p-8">
        <BrandMark subtitle="NDR Rescue" />
        <div className="flex flex-col gap-2">
          <h1 className="text-[22px] leading-[1.25] font-semibold tracking-[-0.015em] text-ink">
            Save failed COD deliveries
          </h1>
          <p className="text-[14px] leading-[1.55] text-ink-secondary">
            Multilingual WhatsApp-style customer rescue in English, Hinglish, Hindi, and Tamil
            with explicit confirmation, idempotent TMS write-back, and a live ops console.
          </p>
        </div>

        <div className="flex flex-col gap-2.5 sm:flex-row">
          <button
            type="button"
            onClick={() => onNavigate("/chat")}
            className="btn-press inline-flex h-11 flex-1 items-center justify-center gap-2 rounded-[6px] bg-accent px-4 text-[14px] font-medium text-panel hover:bg-accent-hover"
          >
            <MessageSquare className="size-4 shrink-0" aria-hidden="true" />
            Open customer chat
            <ArrowRight className="size-4 shrink-0" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => onNavigate("/ops")}
            className="btn-press inline-flex h-11 flex-1 items-center justify-center gap-2 rounded-[6px] border border-border-control bg-panel px-4 text-[14px] font-medium text-ink hover:bg-hover"
          >
            <Headphones className="size-4 shrink-0" aria-hidden="true" />
            Open ops console
          </button>
        </div>

        <p className="border-t border-border-hairline pt-4 text-[12px] leading-[1.5] text-ink-muted">
          Local deterministic intent rules (zero customer free text sent to cloud LLMs). Global
          live STOP suppression, IST slot validation, and append-only audit timeline.
        </p>
      </div>
    </main>
  );
}
