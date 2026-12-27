import { useEffect, useRef, useState } from "react";
import { SlidersHorizontal, X } from "lucide-react";
import type { OpsFilterParams } from "../../lib/api";
import { Button } from "../ui/Button";

interface FilterBarProps {
  filters: OpsFilterParams;
  onChange: (next: OpsFilterParams) => void;
  onReset: () => void;
}

const QUICK_TABS: Array<{ id: string; label: string; apply: Partial<OpsFilterParams> }> = [
  { id: "all", label: "All", apply: { status: undefined, escalated: undefined, takeover_active: undefined } },
  { id: "escalated", label: "Escalated", apply: { status: undefined, escalated: true, takeover_active: undefined } },
  { id: "takeover", label: "Takeover", apply: { status: undefined, escalated: undefined, takeover_active: true } },
  { id: "opted_out", label: "Opted out", apply: { status: "OPTED_OUT", escalated: undefined, takeover_active: undefined } },
];

export function FilterBar({ filters, onChange, onReset }: FilterBarProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    }
    function onClickOutside(e: MouseEvent) {
      const target = e.target as Node;
      if (
        popoverRef.current &&
        !popoverRef.current.contains(target) &&
        triggerRef.current &&
        !triggerRef.current.contains(target)
      ) {
        setOpen(false);
      }
    }
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClickOutside);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onClickOutside);
    };
  }, [open]);

  const activeTab = filters.status === "OPTED_OUT"
    ? "opted_out"
    : filters.escalated
      ? "escalated"
      : filters.takeover_active
        ? "takeover"
        : "all";

  const extraCount = [filters.reason_code, filters.language, filters.brand, filters.include_eval ? "eval" : ""].filter(
    Boolean,
  ).length;

  return (
    <div className="relative flex flex-wrap items-center justify-between gap-2 border-b border-border-hairline px-3 py-2">
      <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Queue filter">
        {QUICK_TABS.map((tab) => {
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isActive}
              onClick={() => onChange({ ...filters, ...tab.apply })}
              className={`h-8 rounded-[6px] px-2.5 text-[12px] font-medium whitespace-nowrap ${
                isActive
                  ? "bg-selected text-accent border border-accent/25"
                  : "text-ink-secondary hover:bg-hover border border-transparent"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div className="flex items-center gap-1">
        <Button
          ref={triggerRef}
          size="sm"
          variant={extraCount > 0 ? "primary" : "secondary"}
          aria-expanded={open}
          aria-haspopup="dialog"
          onClick={() => setOpen((v) => !v)}
        >
          <SlidersHorizontal className="size-3.5" strokeWidth={1.6} aria-hidden="true" />
          Filters{extraCount > 0 ? ` (${extraCount})` : ""}
        </Button>
      </div>

      {open ? (
        <div
          ref={popoverRef}
          role="dialog"
          aria-label="Additional queue filters"
          className="absolute right-3 top-12 z-30 w-72 rounded-[10px] border border-border-hairline bg-panel p-3.5 shadow-[0_8px_24px_rgba(31,27,22,0.08)]"
        >
          <div className="mb-3 flex items-center justify-between">
            <span className="text-[13px] font-semibold text-ink">Filter queue</span>
            <button
              type="button"
              aria-label="Close filters"
              onClick={() => {
                setOpen(false);
                triggerRef.current?.focus();
              }}
              className="rounded-[4px] p-1 text-ink-muted hover:bg-hover hover:text-ink"
            >
              <X className="size-4" aria-hidden="true" />
            </button>
          </div>
          <div className="flex flex-col gap-3">
            <label className="flex flex-col gap-1 text-[12px] font-medium text-ink-secondary">
              Reason code
              <select
                value={filters.reason_code ?? ""}
                onChange={(e) =>
                  onChange({ ...filters, reason_code: e.target.value || undefined })
                }
                className="h-9 rounded-[6px] border border-border-control bg-panel px-2 text-[13px] text-ink"
              >
                <option value="">All reasons</option>
                <option value="CUSTOMER_NOT_REACHABLE">Not reachable</option>
                <option value="ADDRESS_ISSUE">Address issue</option>
                <option value="FUTURE_DELIVERY_REQUESTED">Later delivery</option>
                <option value="CUSTOMER_REFUSED">Refused</option>
                <option value="COD_NOT_READY">COD not ready</option>
              </select>
            </label>

            <label className="flex flex-col gap-1 text-[12px] font-medium text-ink-secondary">
              Language
              <select
                value={filters.language ?? ""}
                onChange={(e) =>
                  onChange({ ...filters, language: e.target.value || undefined })
                }
                className="h-9 rounded-[6px] border border-border-control bg-panel px-2 text-[13px] text-ink"
              >
                <option value="">All languages</option>
                <option value="en">English (EN)</option>
                <option value="hinglish">Hinglish (HL)</option>
                <option value="hi">Hindi (HI)</option>
                <option value="ta">Tamil (TA)</option>
              </select>
            </label>

            <label className="flex items-center gap-2 text-[13px] text-ink">
              <input
                type="checkbox"
                checked={Boolean(filters.include_eval)}
                onChange={(e) =>
                  onChange({ ...filters, include_eval: e.target.checked || undefined })
                }
                className="size-4 accent-accent"
              />
              Include eval/sandbox runs
            </label>

            <div className="flex items-center justify-between pt-1">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  onReset();
                  setOpen(false);
                }}
              >
                Reset filters
              </Button>
              <Button size="sm" variant="primary" onClick={() => setOpen(false)}>
                Done
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
