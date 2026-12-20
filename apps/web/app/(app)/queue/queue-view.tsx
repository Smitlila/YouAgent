"use client";

import { useQuery } from "@tanstack/react-query";
import { ListVideo, RefreshCw, Sparkles } from "lucide-react";
import Link from "next/link";
import { Tabs } from "radix-ui";
import { useCallback, useMemo, useState } from "react";

import { PageHeader } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { keys } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import { QUEUE_FILTERS, type QueueFilterKey, isProcessing, pickLiveRuns } from "@/lib/runs";

import { RunCard } from "./run-card";

const POLL_MS = 4_000;

export function QueueView() {
  const [filter, setFilter] = useState<QueueFilterKey>("all");
  const [announcement, setAnnouncement] = useState("");
  const runs = useQuery({
    queryKey: keys.runs,
    queryFn: () => api.listRuns({ limit: 100 }),
    // Poll while anything is processing: covers the runs without a live stream.
    refetchInterval: (query) =>
      query.state.data?.items.some((r) => isProcessing(r.status)) ? POLL_MS : false,
  });

  const items = useMemo(() => runs.data?.items ?? [], [runs.data]);
  const live = useMemo(() => pickLiveRuns(items), [items]);
  const counts = useMemo(() => {
    const result: Record<string, number> = {};
    for (const f of QUEUE_FILTERS) {
      const allowed: readonly string[] = f.statuses;
      result[f.key] =
        f.key === "all" ? items.length : items.filter((r) => allowed.includes(r.status)).length;
    }
    return result;
  }, [items]);
  const announce = useCallback((text: string) => setAnnouncement(text), []);

  return (
    <>
      <PageHeader
        title="Production queue"
        description="Every video in progress, waiting for you, or finished. Progress updates live."
        action={
          <div className="flex gap-2">
            <Button
              variant="secondary"
              onClick={() => void runs.refetch()}
              loading={runs.isFetching && !runs.isPending}
            >
              <RefreshCw aria-hidden="true" className="size-4" />
              Refresh
            </Button>
            <Button asChild>
              <Link href="/assistant">
                <Sparkles aria-hidden="true" className="size-4" />
                New request
              </Link>
            </Button>
          </div>
        }
      />
      {/* One polite announcement at a time, for status changes of any run. */}
      <div role="status" aria-live="polite" className="sr-only">
        {announcement}
      </div>

      {runs.isPending ? (
        <LoadingState label="Loading the queue" rows={3} />
      ) : runs.isError ? (
        <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={ListVideo}
          title="Nothing in the queue yet"
          description="Ask the assistant for a video. Its progress appears here, live."
          action={
            <Button asChild>
              <Link href="/assistant">Open the assistant</Link>
            </Button>
          }
        />
      ) : (
        <Tabs.Root value={filter} onValueChange={(v) => setFilter(v as QueueFilterKey)}>
          <Tabs.List
            aria-label="Filter runs"
            className="mb-5 flex gap-1 overflow-x-auto rounded-lg border border-border bg-surface p-1"
          >
            {QUEUE_FILTERS.map((f) => (
              <Tabs.Trigger
                key={f.key}
                value={f.key}
                className="rounded-md px-3 py-1.5 text-sm font-medium whitespace-nowrap text-muted hover:text-fg data-[state=active]:bg-accent-soft data-[state=active]:text-accent-soft-fg"
              >
                {f.label} <span className="tabular-nums">({counts[f.key] ?? 0})</span>
              </Tabs.Trigger>
            ))}
          </Tabs.List>
          {QUEUE_FILTERS.map((f) => {
            const allowed: readonly string[] = f.statuses;
            const shown = f.key === "all" ? items : items.filter((r) => allowed.includes(r.status));
            return (
              <Tabs.Content key={f.key} value={f.key} className="outline-none">
                {shown.length === 0 ? (
                  <p className="rounded-xl border border-dashed border-border-strong p-8 text-center text-sm text-muted">
                    No runs here right now.
                  </p>
                ) : (
                  <ul className="space-y-4">
                    {shown.map((run) => (
                      <li key={run.id}>
                        <RunCard run={run} live={live.has(run.id)} onAnnounce={announce} />
                      </li>
                    ))}
                  </ul>
                )}
              </Tabs.Content>
            );
          })}
          {runs.data?.next_cursor ? (
            <p className="mt-4 text-center text-sm text-muted">Showing the latest 100 runs.</p>
          ) : null}
        </Tabs.Root>
      )}
    </>
  );
}
