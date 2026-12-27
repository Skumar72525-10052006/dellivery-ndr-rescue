import type { TimelineEventItem } from "../../lib/api";
import { formatIstTime } from "../../lib/utils";

export function TimelineView({ events }: { events: TimelineEventItem[] }) {
  if (events.length === 0) {
    return <p className="text-[13px] text-ink-muted">No timeline events recorded yet.</p>;
  }

  return (
    <div className="overflow-x-auto rounded-[8px] border border-border-hairline bg-panel">
      <table className="w-full border-collapse text-start text-[12px]">
        <thead>
          <tr className="border-b border-border-hairline bg-recessed text-ink-secondary">
            <th scope="col" className="px-3 py-2 text-start font-medium">
              Time (IST)
            </th>
            <th scope="col" className="px-3 py-2 text-start font-medium">
              Event
            </th>
            <th scope="col" className="px-3 py-2 text-start font-medium">
              Actor
            </th>
            <th scope="col" className="px-3 py-2 text-start font-medium">
              Details
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-hairline">
          {events.map((ev) => {
            const hasMeta = Object.keys(ev.metadata).length > 0;
            return (
              <tr key={ev.event_id}>
                <td
                  className="px-3 py-2 font-mono text-[11px] text-ink-muted tabular whitespace-nowrap"
                  title={`UTC: ${ev.occurred_at}`}
                >
                  {formatIstTime(ev.occurred_at)}
                </td>
                <td className="px-3 py-2 font-mono text-[11px] font-medium text-ink">
                  {ev.event_type}
                </td>
                <td className="px-3 py-2 text-ink-secondary">{ev.actor}</td>
                <td className="px-3 py-2 text-ink-muted">
                  {hasMeta ? (
                    <details className="cursor-pointer">
                      <summary className="text-[11px] text-ink-secondary select-none">
                        Metadata
                      </summary>
                      <pre className="mt-1 overflow-x-auto rounded-[4px] bg-recessed p-2 font-mono text-[11px] text-ink">
                        {JSON.stringify(ev.metadata, null, 2)}
                      </pre>
                    </details>
                  ) : (
                    <span>—</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
