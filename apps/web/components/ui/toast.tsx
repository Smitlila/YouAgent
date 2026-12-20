"use client";

import { X } from "lucide-react";
import { Toast } from "radix-ui";
import { type ReactNode, createContext, useCallback, useContext, useMemo, useState } from "react";

import { cn } from "@/lib/cn";

type ToastTone = "success" | "info" | "error";

interface ToastItem {
  id: number;
  title: string;
  description?: ReactNode;
  tone: ToastTone;
}

interface ToastApi {
  show: (toast: Omit<ToastItem, "id">) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

export function useToast(): ToastApi {
  const value = useContext(ToastContext);
  if (!value) throw new Error("useToast must be used inside <ToastProvider>.");
  return value;
}

const toneClasses: Record<ToastTone, string> = {
  success: "border-l-4 border-l-[var(--success-fg)]",
  info: "border-l-4 border-l-[var(--info-fg)]",
  error: "border-l-4 border-l-[var(--danger)]",
};

/** Radix toasts: announced politely to screen readers, dismissible with Escape or the button. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const show = useCallback((toast: Omit<ToastItem, "id">) => {
    setItems((current) => [...current.slice(-3), { ...toast, id: Date.now() + Math.random() }]);
  }, []);
  const api = useMemo(() => ({ show }), [show]);

  return (
    <ToastContext.Provider value={api}>
      <Toast.Provider swipeDirection="right" duration={6000}>
        {children}
        {items.map((item) => (
          <Toast.Root
            key={item.id}
            type={item.tone === "error" ? "foreground" : "background"}
            onOpenChange={(open) => {
              if (!open) setItems((current) => current.filter((t) => t.id !== item.id));
            }}
            className={cn(
              "flex items-start gap-3 rounded-lg border border-border bg-surface p-4 text-sm shadow-lg",
              toneClasses[item.tone],
            )}
          >
            <div className="min-w-0 flex-1 space-y-1">
              <Toast.Title className="font-semibold text-fg">{item.title}</Toast.Title>
              {item.description ? (
                <Toast.Description className="text-muted">{item.description}</Toast.Description>
              ) : null}
            </div>
            <Toast.Close
              aria-label="Dismiss notification"
              className="rounded-md p-1 text-muted hover:bg-surface-2 hover:text-fg"
            >
              <X aria-hidden="true" className="size-4" />
            </Toast.Close>
          </Toast.Root>
        ))}
        <Toast.Viewport className="fixed right-0 bottom-0 z-50 flex w-full max-w-sm flex-col gap-2 p-4 outline-none" />
      </Toast.Provider>
    </ToastContext.Provider>
  );
}
