"use client";

/** Data hooks over the typed API client (TanStack Query). One place for every query key. */
import type { Schemas } from "@youagent/contracts";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/errors";

export const keys = {
  me: ["me"] as const,
  channels: ["channels"] as const,
  profile: (channelId: string) => ["profile", channelId] as const,
  providers: ["providers"] as const,
  budget: ["budget"] as const,
  runs: ["runs"] as const,
  run: (runId: string) => ["run", runId] as const,
};

export type Channel = Schemas["ChannelOut"];
export type Run = Schemas["RunOut"];
export type RunDetail = Schemas["RunDetail"];

export function isUnauthenticated(error: unknown): boolean {
  return error instanceof ApiError && error.code === "unauthenticated";
}

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: async () => {
      try {
        return await api.me();
      } catch (error) {
        if (isUnauthenticated(error)) return null; // signed out is a state, not an error
        throw error;
      }
    },
    staleTime: 60_000,
  });
}

/** The owner's channels, oldest first (the UI works with the first channel, like the API). */
export function useChannels() {
  return useQuery({
    queryKey: keys.channels,
    queryFn: async () => {
      const page = await api.listChannels();
      return [...page.items].sort((a, b) => (a.id < b.id ? -1 : 1));
    },
  });
}

/** A channel's profile, or null when it has none (the channel then uses the defaults). */
export async function fetchProfile(channelId: string) {
  const page = await api.listProfiles(channelId);
  return page.items[0] ?? null;
}

export function useProfile(channelId: string | undefined) {
  return useQuery({
    queryKey: keys.profile(channelId ?? "none"),
    enabled: Boolean(channelId),
    queryFn: () => fetchProfile(channelId as string),
  });
}

export function useProviders() {
  return useQuery({ queryKey: keys.providers, queryFn: () => api.providers(), staleTime: 30_000 });
}

export function useBudget() {
  return useQuery({ queryKey: keys.budget, queryFn: () => api.budget(), staleTime: 30_000 });
}
