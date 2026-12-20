"use client";

import { useQueryClient } from "@tanstack/react-query";
import type { Route } from "next";
import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { FullPageStatus } from "@/components/auth-gate";
import { ThemeSwitch } from "@/components/theme-menu";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/states";
import { keys, useMe } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import { safeNext } from "@/lib/navigation";

export function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const me = useMe();
  const next = safeNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [missing, setMissing] = useState<{ email?: string; password?: string }>({});
  const [submitting, setSubmitting] = useState(false);
  const errorRef = useRef<HTMLDivElement>(null);

  // Already signed in: go straight on.
  useEffect(() => {
    if (me.data) router.replace(next as Route);
  }, [me.data, next, router]);

  useEffect(() => {
    if (error) errorRef.current?.focus();
  }, [error]);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const problems = {
      email: email.trim() ? undefined : "Enter your email.",
      password: password ? undefined : "Enter your password.",
    };
    setMissing(problems);
    if (problems.email || problems.password) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.login({ email: email.trim(), password });
      queryClient.setQueryData(keys.me, result.user);
      router.replace(next as Route);
    } catch (caught) {
      setError(caught);
      setPassword("");
      setSubmitting(false);
    }
  }

  if (me.data) return <FullPageStatus label="Signing you in…" />;

  return (
    <div className="flex min-h-dvh flex-col">
      <header className="flex justify-end p-4">
        <ThemeSwitch />
      </header>
      <main className="flex flex-1 items-center justify-center px-4 pb-16">
        <div className="w-full max-w-sm space-y-6">
          <div className="space-y-2 text-center">
            <span
              aria-hidden="true"
              className="mx-auto flex size-11 items-center justify-center rounded-xl bg-accent text-lg font-bold text-accent-fg"
            >
              Y
            </span>
            <h1 className="text-2xl font-semibold tracking-tight text-fg">Sign in to YouAgent</h1>
            <p className="text-sm text-muted">Your personal Shorts studio.</p>
          </div>
          <Card className="p-6">
            <form className="space-y-4" onSubmit={onSubmit} noValidate>
              {error ? (
                <div ref={errorRef} tabIndex={-1} className="outline-none">
                  <ErrorState error={error} compact />
                </div>
              ) : null}
              <Field label="Email" error={missing.email}>
                <Input
                  type="email"
                  name="email"
                  autoComplete="username"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </Field>
              <Field label="Password" error={missing.password}>
                <Input
                  type="password"
                  name="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </Field>
              <Button type="submit" className="w-full" loading={submitting}>
                Sign in
              </Button>
            </form>
          </Card>
          <p className="text-center text-xs text-muted">
            No account yet? Create the owner account with{" "}
            <code className="font-mono">make create-owner</code>.
          </p>
        </div>
      </main>
    </div>
  );
}
