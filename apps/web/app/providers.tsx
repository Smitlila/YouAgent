"use client";

import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import { type ReactNode, useState } from "react";

import { ToastProvider } from "@/components/ui/toast";
import { isUnauthenticated, keys } from "@/hooks/queries";
import { ApiError } from "@/lib/errors";

/** Retries transient failures only: never auth, validation or state conflicts. */
function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status > 0 && error.status < 500) return false;
  return failureCount < 2;
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(() => {
    // When any request reports an expired session, mark the owner signed out: the auth gate
    // then sends them to the login page (see components/auth-gate.tsx).
    const onError = (error: unknown) => {
      if (isUnauthenticated(error)) queryClient.setQueryData(keys.me, null);
    };
    const queryClient: QueryClient = new QueryClient({
      queryCache: new QueryCache({ onError }),
      mutationCache: new MutationCache({ onError }),
      defaultOptions: {
        queries: { retry: shouldRetry, refetchOnWindowFocus: true, staleTime: 5_000 },
        mutations: { retry: false },
      },
    });
    return queryClient;
  });

  return (
    <ThemeProvider attribute="class" defaultTheme="system" enableSystem disableTransitionOnChange>
      <QueryClientProvider client={client}>
        <ToastProvider>{children}</ToastProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
