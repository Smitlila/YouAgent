import type { Metadata } from "next";
import { Suspense } from "react";

import { FullPageStatus } from "@/components/auth-gate";

import { LoginForm } from "./login-form";

export const metadata: Metadata = { title: "Sign in" };

export default function LoginPage() {
  return (
    <Suspense fallback={<FullPageStatus label="Loading…" />}>
      <LoginForm />
    </Suspense>
  );
}
