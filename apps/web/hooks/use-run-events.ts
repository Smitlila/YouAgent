"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { keys } from "@/hooks/queries";
import { type RunEvent, RunEventStream, describeEvent } from "@/lib/sse";

export interface ActivityItem {
  seq: number;
  text: string;
  at: string;
}

const KEEP = 8;
const REFRESH_DELAY_MS = 400;

/**
 * Follows one run's live events while `enabled`. Keeps the latest activity lines and refreshes
 * the run (and the queue list on status changes), batching bursts of events into one refetch.
 */
export function useRunEvents(
  runId: string,
  enabled: boolean,
  onStatusChange?: (event: RunEvent) => void,
) {
  const queryClient = useQueryClient();
  const [activity, setActivity] = useState<ActivityItem[]>([]);
  const callback = useRef(onStatusChange);
  useEffect(() => {
    callback.current = onStatusChange;
  });

  useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let refreshList = false;
    const scheduleRefresh = (list: boolean) => {
      refreshList ||= list;
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        void queryClient.invalidateQueries({ queryKey: keys.run(runId) });
        if (refreshList) void queryClient.invalidateQueries({ queryKey: keys.runs });
        refreshList = false;
      }, REFRESH_DELAY_MS);
    };

    const stream = new RunEventStream(runId, {
      onEvent: (event) => {
        setActivity((items) =>
          [{ seq: event.seq, text: describeEvent(event), at: event.created_at }, ...items].slice(
            0,
            KEEP,
          ),
        );
        const statusChanged = event.type === "run.status_changed";
        if (statusChanged) callback.current?.(event);
        scheduleRefresh(statusChanged);
      },
      onEnd: () => scheduleRefresh(true),
      // The stream gave up (for example the session ended): the queue keeps polling.
      onFailure: () => scheduleRefresh(true),
    });
    stream.start();
    return () => {
      stream.stop();
      if (timer) clearTimeout(timer);
    };
  }, [enabled, runId, queryClient]);

  return { activity };
}
