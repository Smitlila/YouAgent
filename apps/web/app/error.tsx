"use client";

import { ErrorState } from "@/components/ui/states";

/** Shown when a page crashes while rendering; the owner can retry without a full reload. */
export default function RouteError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="mx-auto max-w-lg p-6 pt-24">
      <ErrorState error={error} onRetry={reset} />
    </main>
  );
}
