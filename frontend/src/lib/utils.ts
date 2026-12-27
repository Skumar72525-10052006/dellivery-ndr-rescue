import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

export type ScriptLang = "en" | "hinglish" | "hi" | "ta" | null;

export function detectDisplayLang(text: string, fallback: ScriptLang = "en"): "en" | "en-IN" | "hi" | "ta" {
  if (/[\u0900-\u097F]/.test(text)) return "hi";
  if (/[\u0B80-\u0BFF]/.test(text)) return "ta";
  if (fallback === "hi") return "hi";
  if (fallback === "ta") return "ta";
  if (fallback === "hinglish") return "en-IN";
  return "en";
}

export function isIndicText(text: string): boolean {
  return /[\u0900-\u097F\u0B80-\u0BFF]/.test(text);
}

/** Format UTC ISO timestamp to compact IST clock time without local midnight drift. */
export function formatIstTime(isoUtc: string): string {
  const parsed = new Date(isoUtc);
  if (Number.isNaN(parsed.getTime())) return "";
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function formatRelativeAge(isoUtc: string): string {
  const parsed = new Date(isoUtc);
  if (Number.isNaN(parsed.getTime())) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

export function formatReasonLabel(code: string): string {
  switch (code) {
    case "CUSTOMER_NOT_REACHABLE":
      return "Not reachable";
    case "ADDRESS_ISSUE":
      return "Address issue";
    case "FUTURE_DELIVERY_REQUESTED":
      return "Later delivery";
    case "CUSTOMER_REFUSED":
      return "Refused";
    case "COD_NOT_READY":
      return "COD not ready";
    default:
      return code.replaceAll("_", " ").toLowerCase();
  }
}

export function formatInr(amount: number | null): string {
  if (amount === null || !Number.isFinite(amount)) return "N/A";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: amount === 0 ? 2 : amount < 1 ? 4 : 2,
    maximumFractionDigits: amount < 1 ? 4 : 2,
  }).format(amount);
}

/** Wrap embedded Latin IDs/AWBs/pincodes inside Indic text in isolated <bdi> chunks. */
export function splitWithBdiSegments(text: string): Array<{ value: string; isLatinId: boolean }> {
  const pattern = /(https?:\/\/\S+|DLV[A-Z0-9_]+|AWB[A-Z0-9_]+|\b[1-9][0-9]{5}\b|\bRs\s+[0-9,]+\b)/g;
  const parts: Array<{ value: string; isLatinId: boolean }> = [];
  let lastIndex = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index ?? 0;
    if (start > lastIndex) {
      parts.push({ value: text.slice(lastIndex, start), isLatinId: false });
    }
    parts.push({ value: match[0], isLatinId: true });
    lastIndex = start + match[0].length;
  }
  if (lastIndex < text.length) {
    parts.push({ value: text.slice(lastIndex), isLatinId: false });
  }
  return parts;
}
