"use client";

import {
  LayoutDashboard,
  ListVideo,
  type LucideIcon,
  Menu,
  PlugZap,
  SlidersHorizontal,
  Sparkles,
  X,
} from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Dialog } from "radix-ui";
import { type ReactNode, useState } from "react";

import { UserMenu } from "@/components/theme-menu";
import { MockBadge } from "@/components/ui/badge";
import { useBudget, useMe, useProviders } from "@/hooks/queries";
import { cn } from "@/lib/cn";

interface NavItem {
  href: Route;
  label: string;
  icon: LucideIcon;
}

export const NAV: readonly NavItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/assistant", label: "Assistant", icon: Sparkles },
  { href: "/queue", label: "Queue", icon: ListVideo },
  { href: "/connections", label: "Connections", icon: PlugZap },
  { href: "/onboarding", label: "Channel setup", icon: SlidersHorizontal },
];

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function NavLinks({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <ul className="space-y-1">
      {NAV.map(({ href, label, icon: Icon }) => {
        const active = isActive(pathname, href);
        return (
          <li key={href}>
            <Link
              href={href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                active
                  ? "bg-accent-soft text-accent-soft-fg"
                  : "text-muted hover:bg-surface-2 hover:text-fg",
              )}
            >
              <Icon aria-hidden="true" className="size-4" />
              {label}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2 rounded-lg px-2 py-1 text-fg">
      <span
        aria-hidden="true"
        className="flex size-8 items-center justify-center rounded-lg bg-accent text-sm font-bold text-accent-fg"
      >
        Y
      </span>
      <span className="text-base font-semibold tracking-tight">YouAgent</span>
    </Link>
  );
}

/**
 * States the operating mode honestly on every page: mock providers make labelled test renders,
 * and nothing is charged or published while live mode is off (spec §02, CLAUDE.md).
 */
function ModeBanner() {
  const providers = useProviders();
  const budget = useBudget();
  const anyMock = providers.data?.some((p) => p.tier === "mock") ?? false;
  const liveOff = budget.data ? !budget.data.live_mode : false;
  if (!anyMock && !liveOff) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border bg-surface px-4 py-2 text-sm text-muted sm:px-6">
      {anyMock ? <MockBadge label="MOCK MODE" /> : null}
      <span>
        {anyMock ? "Mock providers are active: every video is a labelled test render. " : ""}
        {liveOff ? "Live mode is off, so nothing is charged or published." : ""}
      </span>
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const me = useMe();
  const [open, setOpen] = useState(false);
  const email = me.data?.email ?? "";

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[16rem_minmax(0,1fr)]">
      <a
        href="#main"
        className="sr-only z-50 rounded-lg bg-accent px-4 py-2 text-accent-fg focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>

      {/* Desktop sidebar */}
      <aside className="sticky top-0 hidden h-dvh flex-col border-r border-border bg-surface px-3 py-4 lg:flex">
        <Brand />
        <nav aria-label="Main" className="mt-6 flex-1">
          <NavLinks />
        </nav>
        <UserMenu email={email} />
      </aside>

      <div className="flex min-w-0 flex-col">
        {/* Mobile top bar */}
        <header className="sticky top-0 z-30 flex items-center justify-between border-b border-border bg-surface/95 px-4 py-2 backdrop-blur lg:hidden">
          <Brand />
          <Dialog.Root open={open} onOpenChange={setOpen}>
            <Dialog.Trigger
              aria-label="Open navigation"
              className="rounded-lg p-2 text-fg hover:bg-surface-2"
            >
              <Menu aria-hidden="true" className="size-5" />
            </Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
              <Dialog.Content className="fixed inset-y-0 right-0 z-50 flex w-72 max-w-[85vw] flex-col border-l border-border bg-surface p-4 shadow-xl">
                <div className="flex items-center justify-between">
                  <Dialog.Title className="text-base font-semibold text-fg">
                    Navigation
                  </Dialog.Title>
                  <Dialog.Close
                    aria-label="Close navigation"
                    className="rounded-lg p-2 text-fg hover:bg-surface-2"
                  >
                    <X aria-hidden="true" className="size-5" />
                  </Dialog.Close>
                </div>
                <Dialog.Description className="sr-only">
                  Go to a section of YouAgent.
                </Dialog.Description>
                <nav aria-label="Main" className="mt-4 flex-1">
                  <NavLinks onNavigate={() => setOpen(false)} />
                </nav>
                <UserMenu email={email} />
              </Dialog.Content>
            </Dialog.Portal>
          </Dialog.Root>
        </header>

        <ModeBanner />
        <main
          id="main"
          tabIndex={-1}
          className="mx-auto w-full max-w-5xl flex-1 px-4 py-6 outline-none sm:px-6 lg:py-10"
        >
          {children}
        </main>
      </div>
    </div>
  );
}

export function PageHeader({
  title,
  description,
  action,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
      <div className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight text-fg sm:text-3xl">{title}</h1>
        {description ? (
          <p className="max-w-2xl text-sm text-muted sm:text-base">{description}</p>
        ) : null}
      </div>
      {action}
    </div>
  );
}
