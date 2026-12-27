import { Ban, Check, ChevronRight, CircleDot, Clock, RefreshCw, XCircle } from "lucide-react";
import type { OpsConversationDetail } from "../../lib/api";

interface RescueRibbonProps {
  detail: OpsConversationDetail;
}

type NodeTone = "done" | "active" | "warn" | "danger" | "idle";

const TONE_CLASS: Record<NodeTone, string> = {
  done: "border-rescued-fg/25 bg-rescued-bg text-rescued-fg",
  active: "border-info-fg/25 bg-info-bg text-info-fg",
  warn: "border-warn-fg/25 bg-warn-bg text-warn-fg",
  danger: "border-danger-fg/25 bg-danger-bg text-danger-fg",
  idle: "border-border-hairline bg-recessed text-ink-muted",
};

/** Signature move: 5 linked operational stages across one horizontal ribbon. */
export function RescueRibbon({ detail }: RescueRibbonProps) {
  const { conversation, write_attempts } = detail;
  const latestWrite = write_attempts[write_attempts.length - 1];
  const optedOut = conversation.opted_out || conversation.state === "OPTED_OUT";
  const hasConfirmed =
    conversation.state === "AWAITING_CONFIRMATION" ||
    conversation.confirmed_action_seq > 0 ||
    latestWrite !== undefined;

  const nodes: Array<{ label: string; sub: string; tone: NodeTone; icon: typeof Check }> = [
    { label: "Attempt", sub: "Failed COD", tone: "done", icon: CircleDot },
    { label: "Opener", sub: conversation.language.toUpperCase(), tone: "done", icon: Check },
    {
      label: "Confirm",
      sub: optedOut
        ? "Blocked"
        : conversation.confirmed_action_seq > 0
          ? `Seq #${conversation.confirmed_action_seq}`
          : conversation.state === "AWAITING_CONFIRMATION"
            ? "Awaiting"
            : "Pending",
      tone: optedOut
        ? "danger"
        : conversation.confirmed_action_seq > 0
          ? "done"
          : conversation.state === "AWAITING_CONFIRMATION"
            ? "warn"
            : hasConfirmed
              ? "active"
              : "idle",
      icon: optedOut ? Ban : conversation.confirmed_action_seq > 0 ? Check : Clock,
    },
    {
      label: "TMS write",
      sub: latestWrite ? latestWrite.status : optedOut ? "Stopped" : "None yet",
      tone: !latestWrite
        ? optedOut
          ? "danger"
          : "idle"
        : latestWrite.status === "SUCCEEDED"
          ? "done"
          : latestWrite.status === "FAILED"
            ? "danger"
            : "warn",
      icon: !latestWrite
        ? Clock
        : latestWrite.status === "SUCCEEDED"
          ? Check
          : latestWrite.status === "FAILED"
            ? XCircle
            : RefreshCw,
    },
    {
      label: "Outcome",
      sub: conversation.state.replaceAll("_", " "),
      tone:
        conversation.state === "RESOLVED"
          ? "done"
          : optedOut || conversation.state === "CLOSED_ABUSE"
            ? "danger"
            : conversation.state === "ESCALATED_TO_OPS" || conversation.state === "PENDING_WRITE"
              ? "warn"
              : "idle",
      icon:
        conversation.state === "RESOLVED"
          ? Check
          : optedOut
            ? Ban
            : CircleDot,
    },
  ];

  return (
    <div
      aria-label="Rescue ribbon"
      className="flex items-center gap-1.5 overflow-x-auto border-b border-border-hairline bg-canvas px-4 py-2.5"
    >
      {nodes.map((node, i) => {
        const Icon = node.icon;
        return (
          <div key={node.label} className="flex shrink-0 items-center gap-1.5">
            <div
              className={`flex items-center gap-2 rounded-[6px] border px-2.5 py-1.5 ${TONE_CLASS[node.tone]}`}
            >
              <Icon className="size-3.5 shrink-0" strokeWidth={1.7} aria-hidden="true" />
              <div className="flex flex-col leading-tight">
                <span className="text-[11px] font-semibold">{node.label}</span>
                <span className="font-mono text-[10px] opacity-85">{node.sub}</span>
              </div>
            </div>
            {i < nodes.length - 1 ? (
              <ChevronRight className="size-3.5 shrink-0 text-ink-muted" aria-hidden="true" />
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
