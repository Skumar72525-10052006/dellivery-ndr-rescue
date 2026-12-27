import type { OpsMetrics } from "../../lib/api";
import { formatInr } from "../../lib/utils";

interface KpiStripProps {
  metrics: OpsMetrics | null;
  loading: boolean;
  error: string | null;
}

function formatDuration(seconds: number | null): string {
  if (seconds === null) return "N/A";
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.round(seconds / 60);
  if (mins < 60) return `${mins}m`;
  return `${(mins / 60).toFixed(1)}h`;
}

export function KpiStrip({ metrics, loading, error }: KpiStripProps) {
  if (error) {
    return (
      <div
        role="alert"
        className="rounded-[8px] border border-danger-fg/25 bg-danger-bg px-4 py-3 text-[13px] text-danger-fg"
      >
        Metrics unavailable: {error}
      </div>
    );
  }

  const cards = [
    {
      label: "Contacted",
      value: metrics ? String(metrics.contacted) : "—",
      sub: metrics ? `${metrics.escalated} escalated` : "Loading",
      highlight: false,
    },
    {
      label: "Rescued (write-back)",
      value: metrics ? `${metrics.rescued_writeback}` : "—",
      sub: metrics ? `${metrics.rescued_pct.toFixed(1)}% of contacted` : "Loading",
      highlight: true,
    },
    {
      label: "Confirmed RTO",
      value: metrics ? String(metrics.confirmed_rto) : "—",
      sub: metrics ? `${metrics.opted_out} opted out` : "Loading",
      highlight: false,
    },
    {
      label: "Delivered (verified)",
      value: metrics ? String(metrics.delivered_verified) : "—",
      sub: "Sandbox pilot",
      highlight: false,
    },
    {
      label: "Median resolve",
      value: metrics ? formatDuration(metrics.median_time_to_resolve_seconds) : "—",
      sub: "Target <2h",
      highlight: false,
    },
    {
      label: "Cost / rescue",
      value: metrics ? formatInr(metrics.cost_per_rescued_inr) : "—",
      sub:
        metrics && metrics.rescued_writeback === 0
          ? "0 rescues in range"
          : metrics
            ? `Total ${formatInr(metrics.total_cost_inr)} (cap ₹10)`
            : "Cap ₹10",
      highlight:
        metrics !== null &&
        metrics.cost_per_rescued_inr !== null &&
        metrics.cost_per_rescued_inr <= 10,
    },
  ];

  return (
    <section
      aria-label="Pilot metrics"
      className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6"
    >
      {cards.map((card) => (
        <div
          key={card.label}
          className="flex min-h-[76px] flex-col justify-between rounded-[8px] border border-border-hairline bg-panel px-3.5 py-2.5"
        >
          <span className="text-[12px] font-medium text-ink-secondary">{card.label}</span>
          {loading && !metrics ? (
            <div className="mt-1 h-7 w-16 rounded-[4px] bg-recessed" />
          ) : (
            <span
              className={`font-mono text-[24px] leading-[1.1] font-medium tabular ${
                card.highlight ? "text-rescued-fg" : "text-ink"
              }`}
            >
              {card.value}
            </span>
          )}
          <span className="mt-0.5 text-[11px] text-ink-muted tabular">{card.sub}</span>
        </div>
      ))}
    </section>
  );
}
