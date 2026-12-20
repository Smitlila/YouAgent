import type { ReactNode } from "react";

import { AppShell } from "@/components/app-shell";
import { AuthGate, SetupGate } from "@/components/auth-gate";

export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <AuthGate>
      <SetupGate>
        <AppShell>{children}</AppShell>
      </SetupGate>
    </AuthGate>
  );
}
