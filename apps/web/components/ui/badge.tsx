import type { ReactNode } from "react";

import { cn } from "@/lib/cn";
import type { Tone } from "@/lib/runs";

const tones: Record<Tone | "accent", string> = {
  neutral: "bg-surface-2 text-fg border-border",
  info: "bg-info-bg text-info-fg border-transparent",
  success: "bg-success-bg text-success-fg border-transparent",
  warning: "bg-warning-bg text-warning-fg border-transparent",
  danger: "bg-danger-bg text-danger-fg border-transparent",
  accent: "bg-accent-soft text-accent-soft-fg border-transparent",
};

export function Badge({
  tone = "neutral",
  className,
  children,
}: {
  tone?: Tone | "accent";
  className?: string;
  children: ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium whitespace-nowrap",
        tones[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/**
 * Marks anything produced by a mock provider (CLAUDE.md: mock and real are kept apart). The
 * text is part of the accessible name, so the label is never conveyed by colour alone.
 */
export function MockBadge({ className, label = "MOCK" }: { className?: string; label?: string }) {
  return (
    <span
      data-mock-badge=""
      className={cn(
        "inline-flex items-center rounded-md bg-mock-bg px-1.5 py-0.5 text-[11px] font-bold tracking-wide text-mock-fg",
        className,
      )}
    >
      {label}
    </span>
  );
}

const TIER_TEXT: Record<string, { label: string; tone: Tone | "accent" }> = {
  mock: { label: "Mock", tone: "warning" },
  local: { label: "Local · free", tone: "success" },
  paid: { label: "Paid", tone: "accent" },
};

/** Provider tier (mock / local / paid). The mock tier also gets the MOCK badge. */
export function TierBadge({ tier }: { tier: string }) {
  if (tier === "mock") return <MockBadge />;
  const info = TIER_TEXT[tier] ?? { label: tier, tone: "neutral" as const };
  return <Badge tone={info.tone}>{info.label}</Badge>;
}
