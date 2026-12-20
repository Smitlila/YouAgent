"use client";

import type { Route } from "next";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useEffect } from "react";

import { Spinner } from "@/components/ui/spinner";
import { ErrorState } from "@/components/ui/states";
import { useChannels, useMe } from "@/hooks/queries";

export function FullPageStatus({ label }: { label: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-dvh items-center justify-center gap-3 text-muted"
    >
      <Spinner className="size-5" />
      <span>{label}</span>
    </div>
  );
}

/** Renders the app only for a signed-in owner; otherwise sends them to the login page. */
export function AuthGate({ children }: { children: ReactNode }) {
  const me = useMe();
  const router = useRouter();
  const pathname = usePathname();
  const signedOut = me.data === null;

  useEffect(() => {
    if (signedOut) router.replace(`/login?next=${encodeURIComponent(pathname)}` as Route);
  }, [signedOut, pathname, router]);

  if (me.isPending) return <FullPageStatus label="Loading YouAgent…" />;
  if (me.isError) {
    return (
      <main className="mx-auto max-w-lg p-6 pt-24">
        <ErrorState error={me.error} onRetry={() => void me.refetch()} />
      </main>
    );
  }
  if (signedOut) return <FullPageStatus label="Taking you to sign in…" />;
  return <>{children}</>;
}

/** A brand-new owner (no channel yet) starts with onboarding (spec §02). */
export function SetupGate({ children }: { children: ReactNode }) {
  const channels = useChannels();
  const router = useRouter();
  const pathname = usePathname();
  const needsSetup = channels.data !== undefined && channels.data.length === 0;
  const onSetupPage = pathname.startsWith("/onboarding");

  useEffect(() => {
    if (needsSetup && !onSetupPage) router.replace("/onboarding");
  }, [needsSetup, onSetupPage, router]);

  if (needsSetup && !onSetupPage) return <FullPageStatus label="Starting setup…" />;
  return <>{children}</>;
}
