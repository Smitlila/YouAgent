"use client";

import { Check, LogOut, Monitor, Moon, Sun } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { DropdownMenu } from "radix-ui";
import { useQueryClient } from "@tanstack/react-query";

import { useToast } from "@/components/ui/toast";
import { keys } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import { cn } from "@/lib/cn";
import { describeError } from "@/lib/errors";

const THEMES = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
] as const;

const itemClasses =
  "flex cursor-default items-center gap-2 rounded-md px-2 py-2 text-sm text-fg outline-none select-none data-[highlighted]:bg-surface-2";

/** The account menu: theme choice and sign out. Fully keyboard operable (Radix menu). */
export function UserMenu({ email }: { email: string }) {
  const { theme, setTheme } = useTheme();
  const router = useRouter();
  const queryClient = useQueryClient();
  const toast = useToast();

  async function signOut() {
    try {
      await api.logout();
    } catch (error) {
      toast.show({
        tone: "error",
        title: "Sign out failed",
        description: describeError(error).message,
      });
      return;
    }
    queryClient.clear();
    queryClient.setQueryData(keys.me, null);
    router.replace("/login");
  }

  return (
    <DropdownMenu.Root>
      {/* The accessible name starts with the visible email (WCAG 2.5.3, label in name). */}
      <DropdownMenu.Trigger className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm text-fg hover:bg-surface-2">
        <span
          aria-hidden="true"
          className="flex size-7 shrink-0 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-accent-soft-fg uppercase"
        >
          {email.slice(0, 1)}
        </span>
        <span className="min-w-0 truncate">{email}</span>
        <span className="sr-only">, account menu</span>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="start"
          sideOffset={6}
          className="z-50 min-w-56 rounded-lg border border-border bg-surface p-1 shadow-lg"
        >
          <DropdownMenu.Label className="px-2 py-1.5 text-xs font-medium text-muted">
            Theme
          </DropdownMenu.Label>
          <DropdownMenu.RadioGroup value={theme ?? "system"} onValueChange={setTheme}>
            {THEMES.map(({ value, label, icon: Icon }) => (
              <DropdownMenu.RadioItem key={value} value={value} className={itemClasses}>
                <Icon aria-hidden="true" className="size-4 text-muted" />
                <span className="flex-1">{label}</span>
                <DropdownMenu.ItemIndicator>
                  <Check aria-hidden="true" className="size-4" />
                </DropdownMenu.ItemIndicator>
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
          <DropdownMenu.Separator className="my-1 h-px bg-border" />
          <DropdownMenu.Item className={cn(itemClasses)} onSelect={() => void signOut()}>
            <LogOut aria-hidden="true" className="size-4 text-muted" />
            Sign out
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

/** A compact theme switch for pages without the account menu (the login page). */
export function ThemeSwitch() {
  const { resolvedTheme, setTheme } = useTheme();
  // The label is constant: the theme is unknown during server rendering (no hydration mismatch).
  return (
    <button
      type="button"
      onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
      aria-label="Toggle dark theme"
      className="rounded-lg p-2 text-muted hover:bg-surface-2 hover:text-fg"
    >
      <Sun aria-hidden="true" className="hidden size-5 dark:block" />
      <Moon aria-hidden="true" className="size-5 dark:hidden" />
    </button>
  );
}
