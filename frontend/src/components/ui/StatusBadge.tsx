import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  CircleDot,
  Clock,
  RefreshCw,
  Undo2,
  XCircle,
} from "lucide-react";
import { cn } from "../../lib/utils";

interface BadgeStyle {
  label: string;
  classes: string;
  icon: typeof CheckCircle2;
}

const STATE_STYLES: Record<string, BadgeStyle> = {
  RESOLVED: {
    label: "Rescued",
    classes: "bg-rescued-bg text-rescued-fg border-rescued-fg/20",
    icon: CheckCircle2,
  },
  SUCCEEDED: {
    label: "Succeeded",
    classes: "bg-rescued-bg text-rescued-fg border-rescued-fg/20",
    icon: CheckCircle2,
  },
  AWAITING_CONFIRMATION: {
    label: "Confirming",
    classes: "bg-warn-bg text-warn-fg border-warn-fg/20",
    icon: Clock,
  },
  PENDING_WRITE: {
    label: "Pending write",
    classes: "bg-warn-bg text-warn-fg border-warn-fg/20",
    icon: RefreshCw,
  },
  RECONCILING: {
    label: "Reconciling",
    classes: "bg-info-bg text-info-fg border-info-fg/20",
    icon: RefreshCw,
  },
  ESCALATED_TO_OPS: {
    label: "Escalated",
    classes: "bg-warn-bg text-warn-fg border-warn-fg/25",
    icon: AlertTriangle,
  },
  OPTED_OUT: {
    label: "Opted out",
    classes: "bg-danger-bg text-danger-fg border-danger-fg/25",
    icon: Ban,
  },
  CLOSED_ABUSE: {
    label: "Closed",
    classes: "bg-danger-bg text-danger-fg border-danger-fg/20",
    icon: XCircle,
  },
  FAILED: {
    label: "Failed",
    classes: "bg-danger-bg text-danger-fg border-danger-fg/25",
    icon: XCircle,
  },
  RTO_CONFIRMED: {
    label: "RTO",
    classes: "bg-neutral-bg text-neutral-fg border-border-hairline",
    icon: Undo2,
  },
  OPEN: {
    label: "Open",
    classes: "bg-neutral-bg text-neutral-fg border-border-hairline",
    icon: CircleDot,
  },
  NEW: {
    label: "New",
    classes: "bg-info-bg text-info-fg border-info-fg/20",
    icon: CircleDot,
  },
};

export interface StatusBadgeProps {
  state: string;
  size?: "sm" | "md";
}

/** Icon + label semantic status pill (never color-only, never animated). */
export function StatusBadge({ state, size = "sm" }: StatusBadgeProps) {
  const cfg = STATE_STYLES[state] ?? {
    label: state.replaceAll("_", " "),
    classes: "bg-neutral-bg text-neutral-fg border-border-hairline",
    icon: CircleDot,
  };
  const Icon = cfg.icon;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-[4px] border font-medium whitespace-nowrap",
        size === "sm" ? "px-1.5 py-0.5 text-[11px] leading-tight" : "px-2 py-1 text-[12px] leading-tight",
        cfg.classes,
      )}
    >
      <Icon className={size === "sm" ? "size-3 shrink-0" : "size-3.5 shrink-0"} strokeWidth={1.7} aria-hidden="true" />
      {cfg.label}
    </span>
  );
}
