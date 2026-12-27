import { useEffect, useState } from "react";
import { Lock, ShieldCheck, X } from "lucide-react";
import {
  type EvalSummaryResponse,
  getOpsBrands,
  getOpsEvalSummary,
  type OpsBrandsResponse,
} from "../../lib/api";
import { formatInr } from "../../lib/utils";
import { Button } from "../ui/Button";

interface RulesEvalDrawerProps {
  open: boolean;
  token: string;
  onClose: () => void;
}

export function RulesEvalDrawer({ open, token, onClose }: RulesEvalDrawerProps) {
  const [brandsData, setBrandsData] = useState<OpsBrandsResponse | null>(null);
  const [evalData, setEvalData] = useState<EvalSummaryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !token) return;
    const ctrl = new AbortController();
    setError(null);
    Promise.all([getOpsBrands(token, ctrl.signal), getOpsEvalSummary(token, ctrl.signal)])
      .then(([b, e]) => {
        if (ctrl.signal.aborted) return;
        setBrandsData(b);
        setEvalData(e);
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Could not load rules or eval summary.");
      });
    return () => {
      ctrl.abort();
    };
  }, [open, token]);

  useEffect(() => {
    if (!open) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const report = evalData?.available ? evalData.report : null;

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-ink/30"
      role="dialog"
      aria-modal="true"
      aria-label="Brand rules and evaluation snapshot"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="flex h-full w-full max-w-lg flex-col border-l border-border-hairline bg-panel shadow-[0_8px_24px_rgba(31,27,22,0.12)]">
        <div className="flex h-14 shrink-0 items-center justify-between border-b border-border-hairline px-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="size-4 text-accent" aria-hidden="true" />
            <h2 className="text-[15px] font-semibold text-ink">Brand Rules (G2) &amp; Eval (G1)</h2>
          </div>
          <Button size="sm" variant="ghost" aria-label="Close panel" onClick={onClose}>
            <X className="size-4" aria-hidden="true" />
          </Button>
        </div>

        <div className="flex flex-1 flex-col gap-5 overflow-y-auto p-4">
          {error ? (
            <div role="alert" className="rounded-[6px] border border-danger-fg/25 bg-danger-bg p-3 text-[12px] text-danger-fg">
              {error}
            </div>
          ) : null}

          <section aria-label="G1 Evaluation Snapshot" className="flex flex-col gap-2.5">
            <h3 className="text-[13px] font-semibold text-ink">G1 Evaluation Snapshot</h3>
            {!evalData ? (
              <div className="h-24 rounded-[8px] bg-recessed" />
            ) : !report ? (
              <p className="rounded-[8px] border border-border-hairline bg-canvas p-3 text-[12px] text-ink-secondary">
                No local eval report found on this server. Run{" "}
                <code className="font-mono text-ink">python evals/run_evaluation.py</code> locally
                to generate the redacted aggregate report (kept out of git).
              </p>
            ) : (
              <div className="flex flex-col gap-3 rounded-[8px] border border-border-hairline bg-canvas p-3.5">
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                  <div>
                    <div className="text-[11px] text-ink-muted">Accuracy</div>
                    <div className="font-mono text-[16px] font-semibold text-ink tabular">
                      {(report.accuracy * 100).toFixed(1)}%
                    </div>
                    <div className="font-mono text-[10px] text-ink-muted tabular">
                      {report.correct}/{report.dataset_total}
                    </div>
                  </div>
                  <div>
                    <div className="text-[11px] text-ink-muted">Cost / rescue</div>
                    <div className="font-mono text-[16px] font-semibold text-rescued-fg tabular">
                      {formatInr(report.cost_per_rescued_inr)}
                    </div>
                    <div className="font-mono text-[10px] text-ink-muted tabular">
                      Cap {formatInr(report.cost_ceiling_inr)}
                    </div>
                  </div>
                  <div>
                    <div className="text-[11px] text-ink-muted">Latency p50</div>
                    <div className="font-mono text-[16px] font-semibold text-ink tabular">
                      {report.latency_p50_ms ?? "—"} ms
                    </div>
                    <div className="font-mono text-[10px] text-ink-muted tabular">
                      p95 {report.latency_p95_ms ?? "—"} ms
                    </div>
                  </div>
                </div>

                <div className="flex flex-col gap-1.5 border-t border-border-hairline pt-2.5">
                  <span className="text-[11px] font-medium text-ink-secondary">By language</span>
                  {Object.entries(report.by_language).map(([lang, stat]) => (
                    <div key={lang} className="flex items-center gap-2 text-[11px]">
                      <span className="w-16 font-mono text-ink-secondary">{lang}</span>
                      <div className="h-2 flex-1 overflow-hidden rounded-[2px] bg-recessed">
                        <div
                          className="h-full bg-chat-out"
                          style={{ width: `${Math.round(stat.acc * 100)}%` }}
                        />
                      </div>
                      <span className="w-16 text-end font-mono text-ink tabular">
                        {stat.ok}/{stat.n}
                      </span>
                    </div>
                  ))}
                </div>

                <div className="flex flex-wrap gap-1.5 border-t border-border-hairline pt-2.5 text-[11px]">
                  <span className="rounded-[4px] bg-rescued-bg px-2 py-0.5 font-mono text-rescued-fg">
                    opt_out {report.by_action.opt_out?.ok ?? 0}/{report.by_action.opt_out?.n ?? 0}
                  </span>
                  <span className="rounded-[4px] bg-rescued-bg px-2 py-0.5 font-mono text-rescued-fg">
                    no_promise {report.by_action.no_promise?.ok ?? 0}/
                    {report.by_action.no_promise?.n ?? 0}
                  </span>
                  <span className="rounded-[4px] bg-rescued-bg px-2 py-0.5 font-mono text-rescued-fg">
                    pin_reject {report.must_reject_pincode.ok}/{report.must_reject_pincode.n}
                  </span>
                  <span className="rounded-[4px] bg-recessed px-2 py-0.5 font-mono text-ink-secondary">
                    rescued {report.rescued_writebacks}
                  </span>
                </div>
              </div>
            )}
          </section>

          <section aria-label="G2 Brand Configurations" className="flex flex-col gap-2.5">
            <h3 className="text-[13px] font-semibold text-ink">G2 Brand Configurations</h3>
            <div className="flex flex-col gap-2">
              {(brandsData?.brands ?? []).map((b) => (
                <div
                  key={b.brand_id}
                  className="rounded-[8px] border border-border-hairline bg-canvas p-3 text-[12px]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-ink">{b.display_name}</span>
                    <span className="font-mono text-[11px] text-ink-muted">{b.brand_id}</span>
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1.5 text-[11px] text-ink-secondary">
                    <span>Tone: {b.tone}</span>
                    <span>·</span>
                    <span>Reminder: {b.reminder_hours}h</span>
                    <span>·</span>
                    <span>Langs: {b.languages.join(", ")}</span>
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section aria-label="Locked Safety Invariants" className="flex flex-col gap-2">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Lock className="size-3.5 text-accent" aria-hidden="true" />
              Locked Safety Invariants (Non-Overridable)
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(brandsData?.locked_safety_invariants ?? []).map((inv) => (
                <span
                  key={inv}
                  className="rounded-[4px] border border-border-hairline bg-recessed px-2 py-1 font-mono text-[11px] text-ink-secondary"
                >
                  {inv}
                </span>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
