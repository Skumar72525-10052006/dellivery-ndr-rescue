interface BrandMarkProps {
  subtitle?: string;
  compact?: boolean;
}

/** Flat single-color parcel-arrow mark validated monochrome at 16px+. */
export function BrandMark({ subtitle = "NDR Desk", compact = false }: BrandMarkProps) {
  return (
    <span className="inline-flex items-center gap-2 select-none">
      <svg
        width={compact ? 22 : 26}
        height={compact ? 22 : 26}
        viewBox="0 0 24 24"
        fill="none"
        aria-hidden="true"
        className="shrink-0"
      >
        <rect x="2" y="2" width="20" height="20" rx="5" fill="#B84A27" />
        <path
          d="M7.5 8.5L12 6l4.5 2.5v5L12 16l-4.5-2.5v-5Z"
          stroke="#FDFBF7"
          strokeWidth="1.6"
          strokeLinejoin="round"
        />
        <path d="M12 11v5M7.5 8.5L12 11l4.5-2.5" stroke="#FDFBF7" strokeWidth="1.5" />
        <path
          d="M15 16.5h3.5m0 0-1.5-1.5m1.5 1.5-1.5 1.5"
          stroke="#FDFBF7"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
      <span className="flex items-baseline gap-1.5 leading-none">
        <span className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
          Dellivery
        </span>
        <span className="text-[12px] font-medium text-ink-muted">{subtitle}</span>
      </span>
    </span>
  );
}
