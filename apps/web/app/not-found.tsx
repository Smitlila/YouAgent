import Link from "next/link";

import { buttonClasses } from "@/components/ui/button";

export default function NotFound() {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 p-6 text-center">
      <p className="text-sm font-medium text-muted">404</p>
      <h1 className="text-2xl font-semibold text-fg">This page does not exist</h1>
      <Link href="/" className={buttonClasses("secondary")}>
        Back to the overview
      </Link>
    </main>
  );
}
