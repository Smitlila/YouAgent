"use client";

import { type ComponentProps, type ReactNode, createContext, useContext, useId } from "react";

import { cn } from "@/lib/cn";

interface FieldContextValue {
  id: string;
  describedBy: string | undefined;
  invalid: boolean;
}

const FieldContext = createContext<FieldContextValue | null>(null);

/** The id, description and error wiring a control inside a Field needs. */
export function useField(): FieldContextValue {
  const value = useContext(FieldContext);
  if (!value) throw new Error("Field controls must be rendered inside <Field>.");
  return value;
}

export interface FieldProps {
  label: ReactNode;
  description?: ReactNode;
  error?: string | null | undefined;
  /** Shown after the label, for example "optional". */
  hint?: ReactNode;
  className?: string;
  children: ReactNode;
}

/**
 * A labelled form control with optional help text and an error message, linked with
 * `aria-describedby` and `aria-invalid` so screen readers announce both.
 */
export function Field({ label, description, error, hint, className, children }: FieldProps) {
  const id = useId();
  const descriptionId = description ? `${id}-description` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [descriptionId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <FieldContext.Provider value={{ id, describedBy, invalid: Boolean(error) }}>
      <div className={cn("flex flex-col gap-1.5", className)}>
        <label htmlFor={id} className="flex items-baseline gap-2 text-sm font-medium text-fg">
          {label}
          {hint ? <span className="text-xs font-normal text-muted">{hint}</span> : null}
        </label>
        {description ? (
          <p id={descriptionId} className="text-sm text-muted">
            {description}
          </p>
        ) : null}
        {children}
        {error ? (
          <p id={errorId} className="text-sm font-medium text-danger-fg">
            {error}
          </p>
        ) : null}
      </div>
    </FieldContext.Provider>
  );
}

const controlClasses = cn(
  "w-full rounded-lg border border-border-strong bg-surface px-3 text-sm text-fg shadow-card",
  "placeholder:text-muted disabled:cursor-not-allowed disabled:opacity-60",
  "aria-invalid:border-danger aria-invalid:ring-1 aria-invalid:ring-danger",
);

export function Input({ className, ...props }: ComponentProps<"input">) {
  const field = useField();
  return (
    <input
      id={field.id}
      aria-describedby={field.describedBy}
      aria-invalid={field.invalid || undefined}
      className={cn(controlClasses, "h-10", className)}
      {...props}
    />
  );
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  const field = useField();
  return (
    <textarea
      id={field.id}
      aria-describedby={field.describedBy}
      aria-invalid={field.invalid || undefined}
      className={cn(controlClasses, "min-h-24 py-2 leading-relaxed", className)}
      {...props}
    />
  );
}

export function Select({ className, children, ...props }: ComponentProps<"select">) {
  const field = useField();
  return (
    <select
      id={field.id}
      aria-describedby={field.describedBy}
      aria-invalid={field.invalid || undefined}
      className={cn(controlClasses, "h-10 pr-8", className)}
      {...props}
    >
      {children}
    </select>
  );
}
