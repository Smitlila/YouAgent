"use client";

import { CheckCircle2, CircleSlash, MonitorPlay } from "lucide-react";

import { Badge, TierBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { type Channel, useProviders } from "@/hooks/queries";
import { categoryLabel, providerState, summarizeProviders, youtubeState } from "@/lib/connections";

/** AI providers per category: tier, model, and whether each is usable (with the fix if not). */
export function ProvidersPanel({ headingLevel = "h2" }: { headingLevel?: "h2" | "h3" }) {
  const providers = useProviders();
  const summary = providers.data ? summarizeProviders(providers.data) : null;
  return (
    <Card aria-labelledby="providers-heading">
      <CardHeader
        id="providers-heading"
        as={headingLevel}
        title="AI providers"
        description={
          summary
            ? `${summary.ready} of ${summary.total} ready. Keys are set in the .env file and are never shown here.`
            : "Which service does each job, and whether it is ready."
        }
      />
      <CardBody>
        {providers.isPending ? (
          <LoadingState label="Loading providers" rows={3} />
        ) : providers.isError ? (
          <ErrorState error={providers.error} onRetry={() => void providers.refetch()} />
        ) : providers.data.length === 0 ? (
          <p className="text-sm text-muted">
            No providers are configured. Check config/providers.yaml.
          </p>
        ) : (
          <ul className="divide-y divide-border rounded-lg border border-border">
            {providers.data.map((provider) => {
              const { label, purpose } = categoryLabel(provider.category);
              const state = providerState(provider);
              return (
                <li
                  key={provider.category}
                  className="flex flex-col gap-2 p-4 sm:flex-row sm:items-start sm:justify-between"
                >
                  <div className="min-w-0 space-y-0.5">
                    <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-fg">
                      {label}
                      <TierBadge tier={provider.tier} />
                    </p>
                    <p className="text-sm text-muted">{purpose}</p>
                    <p className="font-mono text-xs text-muted">
                      {provider.provider} · {provider.model}
                    </p>
                  </div>
                  <div className="text-sm sm:max-w-xs sm:text-right">
                    {state.kind === "ready" ? (
                      <p className="inline-flex items-center gap-1.5 font-medium text-success-fg">
                        <CheckCircle2 aria-hidden="true" className="size-4" />
                        {state.text}
                      </p>
                    ) : (
                      <div className="space-y-1">
                        <p className="inline-flex items-center gap-1.5 font-medium text-warning-fg">
                          <CircleSlash aria-hidden="true" className="size-4" />
                          Not available
                        </p>
                        <p className="text-muted">{state.text}</p>
                        <p className="text-fg">{state.fix}</p>
                      </div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

/** The channel's YouTube connection, shown separately from the AI providers. */
export function YouTubePanel({
  channel,
  headingLevel = "h2",
}: {
  channel: Channel | undefined;
  headingLevel?: "h2" | "h3";
}) {
  const state = youtubeState(channel?.connection_status ?? "not_connected");
  return (
    <Card aria-labelledby="youtube-heading">
      <CardHeader
        id="youtube-heading"
        as={headingLevel}
        title="YouTube channel"
        description="Publishing always needs your approval, and uploads start private."
      />
      <CardBody className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className="flex size-10 items-center justify-center rounded-lg bg-surface-2 text-fg">
            <MonitorPlay aria-hidden="true" className="size-5" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium text-fg">{channel?.name ?? "Your channel"}</p>
            <Badge tone={state.tone}>{state.label}</Badge>
          </div>
          <Button variant="secondary" disabled aria-describedby="youtube-detail">
            Connect YouTube
          </Button>
        </div>
        <p id="youtube-detail" className="text-sm text-muted">
          {state.detail}
        </p>
        {channel ? (
          <p className="text-sm text-muted">
            Public publishing:{" "}
            <span className="font-medium text-fg">
              {channel.public_publishing_enabled ? "allowed" : "off (private only)"}
            </span>
          </p>
        ) : null}
      </CardBody>
    </Card>
  );
}
