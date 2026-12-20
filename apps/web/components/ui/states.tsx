"use client";

import { AlertTriangle, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/cn";
import { describeError } from "@/lib/errors";

/** Loading state: skeleton rows with a screen-reader label. */
export function LoadingState({
  label,
  rows = 3,
  className,
}: {
  label: string;
  rows?: number;
  className?: string;
}) {
  return (
    <div role="status" aria-live="polite" className={cn("space-y-3", className)}>
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-16 w-full" />
      ))}
    </div>
  );
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  className,
}: {
  icon: LucideIcon;
  title: string;
  description: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center gap-3 rounded-xl border border-dashed border-border-strong px-6 py-12 text-center",
        className,
      )}
    >
      <span className="flex size-11 items-center justify-center rounded-full bg-accent-soft text-accent-soft-fg">
        <Icon aria-hidden="true" className="size-5" />
      </span>
      <div className="space-y-1">
        <p className="text-base font-semibold text-fg">{title}</p>
        <div className="max-w-md text-sm text-muted">{description}</div>
      </div>
      {action}
    </div>
  );
}

/** Error state with a plain explanation, what to do, a retry button and the correlation id. */
export function ErrorState({
  error,
  onRetry,
  className,
  compact = false,
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
  compact?: boolean;
}) {
  const info = describeError(error);
  return (
    <div
      role="alert"
      className={cn(
        "flex gap-3 rounded-xl border border-danger/40 bg-danger-bg text-danger-fg",
        compact ? "p-3" : "p-5",
        className,
      )}
    >
      <AlertTriangle aria-hidden="true" className="mt-0.5 size-5 shrink-0" />
      <div className="min-w-0 flex-1 space-y-1 text-sm">
        <p className="font-semibold">{info.title}</p>
        <p>{info.message}</p>
        {info.action ? <p>{info.action}</p> : null}
        {info.correlationId ? (
          <p className="font-mono text-xs opacity-80">Reference: {info.correlationId}</p>
        ) : null}
        {onRetry ? (
          <Button variant="secondary" size="sm" className="mt-2" onClick={onRetry}>
            Try again
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** An inline notice (not an error): information the owner should see. */
export function Notice({
  tone = "info",
  title,
  children,
  icon: Icon,
  className,
}: {
  tone?: "info" | "warning" | "success";
  title?: string;
  children: ReactNode;
  icon?: LucideIcon;
  className?: string;
}) {
  const tones = {
    info: "bg-info-bg text-info-fg",
    warning: "bg-warning-bg text-warning-fg",
    success: "bg-success-bg text-success-fg",
  };
  return (
    <div className={cn("flex gap-3 rounded-xl p-4 text-sm", tones[tone], className)}>
      {Icon ? <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" /> : null}
      <div className="space-y-1">
        {title ? <p className="font-semibold">{title}</p> : null}
        <div>{children}</div>
      </div>
    </div>
  );
}
