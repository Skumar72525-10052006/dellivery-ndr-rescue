import type { ScriptLang } from "../../lib/utils";

const META: Record<string, { code: string; label: string }> = {
  en: { code: "EN", label: "English" },
  hinglish: { code: "HL", label: "Hinglish (Roman Hindi)" },
  hi: { code: "HI", label: "Hindi (Devanagari script)" },
  ta: { code: "TA", label: "Tamil (Tamil script)" },
};

export function LanguageTag({ lang }: { lang: ScriptLang }) {
  const info = lang ? META[lang] : undefined;
  const code = info?.code ?? "?";
  const label = info?.label ?? "Language unknown";
  return (
    <span
      title={label}
      aria-label={label}
      className="inline-flex h-5 items-center rounded-[4px] border border-border-hairline bg-recessed px-1.5 font-mono text-[11px] font-medium text-ink-secondary"
    >
      {code}
    </span>
  );
}
