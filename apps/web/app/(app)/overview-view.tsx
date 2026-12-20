"use client";

import { ArrowRight, ListVideo, PlugZap, SlidersHorizontal, Sparkles } from "lucide-react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";

import { PageHeader } from "@/components/app-shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, Notice } from "@/components/ui/states";
import { keys, useBudget, useChannels, useProfile, useProviders } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import { summarizeProviders, youtubeState } from "@/lib/connections";
import { formatUsd } from "@/lib/money";
import { missingSetup } from "@/lib/onboarding";
import { statusInfo } from "@/lib/runs";

function Stat({ label, value, pending }: { label: string; value: string; pending: boolean }) {
  return (
    <div className="space-y-1">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="text-2xl font-semibold tracking-tight text-fg tabular-nums">
        {pending ? <Skeleton className="h-8 w-16" /> : value}
      </dd>
    </div>
  );
}

export function OverviewView() {
  const channels = useChannels();
  const channel = channels.data?.[0];
  const profile = useProfile(channel?.id);
  const providers = useProviders();
  const budget = useBudget();
  const runs = useQuery({ queryKey: keys.runs, queryFn: () => api.listRuns({ limit: 100 }) });

  const missing = profile.data !== undefined ? missingSetup(profile.data) : [];
  const groups = { active: 0, needs_you: 0, done: 0, stopped: 0 };
  for (const run of runs.data?.items ?? []) groups[statusInfo(run.status).group] += 1;
  const providerSummary = providers.data ? summarizeProviders(providers.data) : null;
  const youtube = youtubeState(channel?.connection_status ?? "not_connected");

  return (
    <>
      <PageHeader
        title={channel ? channel.name : "Overview"}
        description="Your studio at a glance."
        action={
          <Button asChild>
            <Link href="/assistant">
              <Sparkles aria-hidden="true" className="size-4" />
              New request
            </Link>
          </Button>
        }
      />

      <div className="space-y-6">
        {missing.length > 0 ? (
          <Notice tone="warning" icon={SlidersHorizontal} title="Finish setting up your channel">
            <p>
              Still to choose: {missing.join(", ")}. YouAgent never assumes a niche.{" "}
              <Link href="/onboarding" className="font-medium underline underline-offset-2">
                Continue setup
              </Link>
            </p>
          </Notice>
        ) : null}

        <Card aria-labelledby="queue-summary">
          <CardHeader
            id="queue-summary"
            title="Production queue"
            action={
              <Button asChild variant="ghost" size="sm">
                <Link href="/queue">
                  Open queue <ArrowRight aria-hidden="true" className="size-4" />
                </Link>
              </Button>
            }
          />
          <CardBody>
            {runs.isError ? (
              <ErrorState error={runs.error} onRetry={() => void runs.refetch()} compact />
            ) : (
              <dl className="grid grid-cols-2 gap-6 sm:grid-cols-4">
                <Stat label="In progress" value={String(groups.active)} pending={runs.isPending} />
                <Stat label="Needs you" value={String(groups.needs_you)} pending={runs.isPending} />
                <Stat label="Done" value={String(groups.done)} pending={runs.isPending} />
                <Stat label="Stopped" value={String(groups.stopped)} pending={runs.isPending} />
              </dl>
            )}
          </CardBody>
        </Card>

        <div className="grid gap-6 md:grid-cols-2">
          <Card aria-labelledby="connections-summary">
            <CardHeader id="connections-summary" title="Connections" />
            <CardBody className="space-y-3 text-sm">
              {providers.isError ? (
                <ErrorState error={providers.error} compact />
              ) : (
                <p className="flex items-center gap-2 text-fg">
                  <PlugZap aria-hidden="true" className="size-4 text-muted" />
                  {providerSummary
                    ? `AI providers: ${providerSummary.ready} of ${providerSummary.total} ready${providerSummary.mock ? ` (${providerSummary.mock} mock)` : ""}`
                    : "Loading providers…"}
                </p>
              )}
              <p className="flex flex-wrap items-center gap-2 text-fg">
                <ListVideo aria-hidden="true" className="size-4 text-muted" />
                YouTube: <Badge tone={youtube.tone}>{youtube.label}</Badge>
              </p>
              <Link
                href="/connections"
                className="inline-block font-medium text-accent-soft-fg underline underline-offset-2"
              >
                View connections
              </Link>
            </CardBody>
          </Card>

          <Card aria-labelledby="budget-summary">
            <CardHeader
              id="budget-summary"
              title="Spending this month"
              description="Actual charges from the cost ledger."
            />
            <CardBody>
              {budget.isError ? (
                <ErrorState error={budget.error} compact />
              ) : (
                <dl className="grid grid-cols-2 gap-6">
                  <Stat
                    label="Spent"
                    value={formatUsd(budget.data?.spent_month_micro_usd)}
                    pending={budget.isPending}
                  />
                  <Stat
                    label="Remaining"
                    value={formatUsd(budget.data?.remaining_month_micro_usd)}
                    pending={budget.isPending}
                  />
                </dl>
              )}
            </CardBody>
          </Card>
        </div>
      </div>
    </>
  );
}
