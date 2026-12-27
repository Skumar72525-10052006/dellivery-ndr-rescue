import { useEffect } from "react";
import type { OpsConversationItem } from "../../lib/api";
import { cn, formatReasonLabel, formatRelativeAge } from "../../lib/utils";
import { Button } from "../ui/Button";
import { LanguageTag } from "../ui/LanguageTag";
import { StatusBadge } from "../ui/StatusBadge";

interface QueueListProps {
  items: OpsConversationItem[];
  selectedId: string | null;
  loading: boolean;
  hasActiveFilters: boolean;
  onSelect: (id: string) => void;
  onResetFilters: () => void;
}

export function QueueList({
  items,
  selectedId,
  loading,
  hasActiveFilters,
  onSelect,
  onResetFilters,
}: QueueListProps) {
  // Fast operator keyboard navigation (j/k or ArrowDown/ArrowUp, 0ms instant switch).
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      if (items.length === 0) return;
      const idx = items.findIndex((x) => x.conversation_id === selectedId);
      if (e.key === "j" || e.key === "ArrowDown") {
        const next = items[Math.min(items.length - 1, idx + 1)];
        if (next) {
          e.preventDefault();
          onSelect(next.conversation_id);
        }
      } else if (e.key === "k" || e.key === "ArrowUp") {
        const prev = items[Math.max(0, idx <= 0 ? 0 : idx - 1)];
        if (prev) {
          e.preventDefault();
          onSelect(prev.conversation_id);
        }
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [items, selectedId, onSelect]);

  if (loading && items.length === 0) {
    return (
      <div className="flex flex-col gap-px p-2" aria-busy="true">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="h-[68px] rounded-[6px] bg-recessed" />
        ))}
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 px-6 py-12 text-center">
        <p className="text-[13px] text-ink-secondary">
          {hasActiveFilters
            ? "No conversations match these filters."
            : "No NDR conversations yet. Open the chat demo or include eval runs."}
        </p>
        {hasActiveFilters ? (
          <Button size="sm" onClick={onResetFilters}>
            Reset filters
          </Button>
        ) : null}
      </div>
    );
  }

  return (
    <ul className="flex flex-col divide-y divide-border-hairline" aria-label="NDR queue">
      {items.map((item) => {
        const isSelected = item.conversation_id === selectedId;
        return (
          <li key={item.conversation_id}>
            <button
              type="button"
              onClick={() => onSelect(item.conversation_id)}
              aria-current={isSelected ? "true" : undefined}
              className={cn(
                "flex w-full flex-col gap-1.5 px-3.5 py-3 text-start",
                isSelected ? "bg-selected" : "bg-panel row-hover",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="min-w-0 truncate font-mono text-[13px] font-medium text-ink tabular">
                  {item.awb}
                </span>
                <div className="flex shrink-0 items-center gap-1.5">
                  <LanguageTag lang={item.language} />
                  <span className="text-[11px] text-ink-muted tabular">
                    {formatRelativeAge(item.updated_at)}
                  </span>
                </div>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[12px] text-ink-secondary">
                  {formatReasonLabel(item.reason_code)} · {item.city}
                </span>
                <span className="shrink-0 font-mono text-[11px] text-ink-muted tabular">
                  {item.masked_phone}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2 pt-0.5">
                <StatusBadge state={item.state} size="sm" />
                {item.takeover_active ? (
                  <span className="rounded-[4px] border border-accent/25 bg-selected px-1.5 py-0.5 text-[11px] font-medium text-accent">
                    Human
                  </span>
                ) : null}
              </div>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
