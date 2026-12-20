"use client";

import type { Schemas } from "@youagent/contracts";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Eye, Radio, RotateCcw } from "lucide-react";
import { useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, Notice } from "@/components/ui/states";
import { useToast } from "@/components/ui/toast";
import { type Run, keys } from "@/hooks/queries";
import { useRunEvents } from "@/hooks/use-run-events";
import { api } from "@/lib/api/client";
import { cn } from "@/lib/cn";
import { newIdempotencyKey } from "@/lib/idempotency";
import { formatUsd } from "@/lib/money";
import {
  STAGES,
  isProcessing,
  runProgress,
  shortId,
  stageIndex,
  statusInfo,
  stepLabel,
} from "@/lib/runs";
import type { RunEvent } from "@/lib/sse";
import { duration, relativeTime } from "@/lib/time";

const STEP_TONE: Record<string, "neutral" | "info" | "success" | "danger"> = {
  running: "info",
  succeeded: "success",
  failed: "danger",
  skipped: "neutral",
};

/** One run in the queue: status, live progress, recent activity, and what the owner can do. */
export function RunCard({
  run,
  live,
  onAnnounce,
}: {
  run: Run;
  live: boolean;
  onAnnounce: (text: string) => void;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const info = statusInfo(run.status);
  const progress = runProgress(run.status);
  const stage = stageIndex(run.status);
  // Refetched whenever the list shows the run changed (updated_at) or an event arrives.
  const detail = useQuery({
    queryKey: [...keys.run(run.id), run.updated_at],
    queryFn: () => api.getRun(run.id),
    placeholderData: (previous) => previous,
  });
  const { activity } = useRunEvents(run.id, live, (event: RunEvent) => {
    const to = typeof event.data.to === "string" ? event.data.to : "";
    if (to) onAnnounce(`Run ${shortId(run.id)}: ${statusInfo(to).label}`);
  });
  const actions = new Set(detail.data?.actions ?? []);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [busy, setBusy] = useState<null | "cancel" | "retry" | "approve" | "reject">(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const cancelKey = useMemo(() => newIdempotencyKey("cancel"), []);

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: keys.runs }),
      queryClient.invalidateQueries({ queryKey: keys.run(run.id) }),
    ]);
  }

  async function cancel() {
    setBusy("cancel");
    setActionError(null);
    try {
      const result = await api.cancelRun(run.id, cancelKey);
      setConfirmCancel(false);
      toast.show(cancelToast(result.in_flight, run.id));
      onAnnounce(`Run ${shortId(run.id)}: Canceled`);
      await refresh();
    } catch (error) {
      setConfirmCancel(false);
      setActionError(error);
    } finally {
      setBusy(null);
    }
  }

  async function act(kind: "retry" | "approve" | "reject") {
    setBusy(kind);
    setActionError(null);
    try {
      if (kind === "retry") await api.retryRun(run.id, newIdempotencyKey("retry"));
      else await api.decideSpend(run.id, kind === "approve", newIdempotencyKey("spend"));
      await refresh();
    } catch (error) {
      setActionError(error);
    } finally {
      setBusy(null);
    }
  }

  const title = detail.data?.brief.prompt;
  const latest = activity[0]?.text;

  return (
    <Card
      aria-labelledby={`run-${run.id}-title`}
      data-run-id={run.id}
      data-status={run.status}
      className="p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1 space-y-1">
          <h3 id={`run-${run.id}-title`} className="line-clamp-2 text-sm font-semibold text-fg">
            {title ??
              (detail.isError ? (
                `Run ${shortId(run.id)}`
              ) : (
                <Skeleton className="h-5 w-64 max-w-full" />
              ))}
          </h3>
          <p className="text-xs text-muted">
            <span className="font-mono">Run {shortId(run.id)}</span> · video {run.sequence} of its
            brief · created {relativeTime(run.created_at)}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {live && isProcessing(run.status) ? (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-accent-soft-fg">
              <Radio
                aria-hidden="true"
                className="size-3.5 animate-pulse motion-reduce:animate-none"
              />
              Live
            </span>
          ) : null}
          <Badge tone={info.tone}>{info.label}</Badge>
        </div>
      </div>

      {progress !== null ? (
        <div className="mt-4 space-y-2">
          <Progress
            value={progress}
            label={`Progress of run ${shortId(run.id)}`}
            valueText={`${info.label}, stage ${(stage ?? 0) + 1} of ${STAGES.length}`}
          />
          <ol
            className="hidden grid-cols-8 gap-1 text-[11px] text-muted sm:grid"
            aria-hidden="true"
          >
            {STAGES.map((s, index) => (
              <li
                key={s.key}
                className={cn(
                  "truncate",
                  stage !== null && index <= stage && "font-medium text-fg",
                )}
              >
                {s.label}
              </li>
            ))}
          </ol>
        </div>
      ) : null}

      <div className="mt-3 space-y-1 text-sm">
        <p className="text-muted">{info.description}</p>
        {isProcessing(run.status) && (latest || run.current_step) ? (
          <p className="text-fg">
            <span className="text-muted">Latest: </span>
            {latest ?? `${stepLabel(run.current_step)} in progress`}
          </p>
        ) : null}
        {run.error_message && ["failed", "blocked", "canceled"].includes(run.status) ? (
          <p className="text-fg">
            <span className="text-muted">Reason: </span>
            {run.error_message}
          </p>
        ) : null}
      </div>

      {run.status === "awaiting_spend_approval" ? (
        <Notice tone="warning" className="mt-4" title="Approve the spending?">
          Estimated cost of the remaining steps:{" "}
          <strong>{formatUsd(run.spend_estimate_micro_usd)}</strong>. Rejecting cancels the run.
        </Notice>
      ) : null}
      {run.status === "awaiting_publish_approval" ? (
        <Notice tone="success" icon={Eye} className="mt-4">
          The video is rendered. Watching, editing and approving it arrive with the studio (M3b).
        </Notice>
      ) : null}

      {actionError ? <ErrorState error={actionError} compact className="mt-4" /> : null}

      {actions.size > 0 ? (
        <div className="mt-4 flex flex-wrap gap-2">
          {actions.has("approve_spend") ? (
            <>
              <Button
                size="sm"
                loading={busy === "approve"}
                disabled={busy !== null}
                onClick={() => void act("approve")}
              >
                Approve spending
              </Button>
              <Button
                size="sm"
                variant="secondary"
                loading={busy === "reject"}
                disabled={busy !== null}
                onClick={() => void act("reject")}
              >
                Reject
              </Button>
            </>
          ) : null}
          {actions.has("retry") ? (
            <Button
              size="sm"
              variant="secondary"
              loading={busy === "retry"}
              disabled={busy !== null}
              onClick={() => void act("retry")}
            >
              <RotateCcw aria-hidden="true" className="size-4" />
              Retry
            </Button>
          ) : null}
          {actions.has("cancel") ? (
            <Button
              size="sm"
              variant="secondary"
              disabled={busy !== null}
              onClick={() => setConfirmCancel(true)}
              aria-label={`Cancel run ${shortId(run.id)}`}
            >
              <Ban aria-hidden="true" className="size-4" />
              Cancel
            </Button>
          ) : null}
        </div>
      ) : null}

      <details className="group mt-4 rounded-lg border border-border">
        <summary className="cursor-pointer rounded-lg px-3 py-2 text-sm font-medium text-fg select-none hover:bg-surface-2">
          Steps and activity
        </summary>
        <div className="space-y-4 border-t border-border p-3">
          {detail.isError ? (
            <ErrorState error={detail.error} onRetry={() => void detail.refetch()} compact />
          ) : (
            <StepList attempts={detail.data?.attempts} />
          )}
          {activity.length > 0 ? (
            <div>
              <p className="text-xs font-medium tracking-wide text-muted uppercase">
                Live activity
              </p>
              <ul className="mt-1 space-y-0.5 text-sm text-fg">
                {activity.map((item) => (
                  <li key={item.seq}>{item.text}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </details>

      <ConfirmDialog
        open={confirmCancel}
        onOpenChange={setConfirmCancel}
        title="Cancel this run?"
        description={
          <>
            <p>
              All remaining work for this video stops and nothing more is started. This cannot be
              undone.
            </p>
            <p>
              Paid calls that were already sent may still be charged; YouAgent lists any it finds.
            </p>
          </>
        }
        confirmLabel="Cancel run"
        cancelLabel="Keep running"
        loading={busy === "cancel"}
        onConfirm={() => void cancel()}
      />
    </Card>
  );
}

function StepList({ attempts }: { attempts: Schemas["StepAttemptOut"][] | undefined }) {
  if (!attempts) return <Skeleton className="h-16 w-full" />;
  if (attempts.length === 0)
    return <p className="text-sm text-muted">No steps have started yet.</p>;
  return (
    <ol className="space-y-1.5">
      {attempts.map((a) => (
        <li
          key={`${a.step}-${a.attempt}`}
          className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm"
        >
          <span className="min-w-28 font-medium text-fg">{stepLabel(a.step)}</span>
          <Badge tone={STEP_TONE[a.status] ?? "neutral"}>{a.status}</Badge>
          {a.attempt > 1 ? <span className="text-xs text-muted">attempt {a.attempt}</span> : null}
          <span className="text-xs text-muted tabular-nums">
            {duration(a.started_at, a.finished_at)}
          </span>
          {a.cost_micro_usd > 0 ? (
            <span className="text-xs text-muted">{formatUsd(a.cost_micro_usd)}</span>
          ) : null}
          {a.error_message ? (
            <span className="w-full text-xs text-danger-fg">{a.error_message}</span>
          ) : null}
        </li>
      ))}
    </ol>
  );
}

function cancelToast(inFlight: Schemas["InFlightCallOut"][], runId: string) {
  if (inFlight.length === 0) {
    return {
      tone: "success" as const,
      title: `Run ${shortId(runId)} canceled`,
      description: "No paid calls were in flight, so nothing more will be charged.",
    };
  }
  const total = inFlight.reduce((sum, call) => sum + call.reserved_micro_usd, 0);
  return {
    tone: "info" as const,
    title: `Run ${shortId(runId)} canceled`,
    description: `${inFlight.length} paid ${inFlight.length === 1 ? "call was" : "calls were"} already sent (${inFlight
      .map((c) => c.provider)
      .join(", ")}). Up to ${formatUsd(total)} may still be charged.`,
  };
}
