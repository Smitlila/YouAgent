import { cn } from "@/lib/cn";

/** A placeholder block while content loads (decorative; the container announces loading). */
export function Skeleton({ className }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={cn("animate-pulse rounded-md bg-surface-2 motion-reduce:animate-none", className)}
    />
  );
}
