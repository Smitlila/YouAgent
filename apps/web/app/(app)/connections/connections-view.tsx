"use client";

import { PageHeader } from "@/components/app-shell";
import { ProvidersPanel, YouTubePanel } from "@/components/connections";
import { ErrorState } from "@/components/ui/states";
import { useChannels } from "@/hooks/queries";

export function ConnectionsView() {
  const channels = useChannels();
  return (
    <>
      <PageHeader
        title="Connections"
        description="AI providers and YouTube are connected separately. Each shows whether it is ready and, if not, exactly what to do."
      />
      <div className="space-y-6">
        <ProvidersPanel />
        {channels.isError ? (
          <ErrorState error={channels.error} onRetry={() => void channels.refetch()} />
        ) : (
          <YouTubePanel channel={channels.data?.[0]} />
        )}
      </div>
    </>
  );
}
