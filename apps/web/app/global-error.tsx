"use client";

/** Last-resort error page (the root layout itself failed), so it brings its own markup. */
export default function GlobalError({
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <html lang="en">
      <body
        style={{
          fontFamily: "system-ui, sans-serif",
          padding: "4rem 1.5rem",
          maxWidth: 520,
          margin: "0 auto",
        }}
      >
        <h1 style={{ fontSize: 22 }}>YouAgent hit an unexpected error</h1>
        <p>Reload the page. If it keeps happening, check the logs with make logs.</p>
        <button type="button" onClick={reset} style={{ marginTop: 16, padding: "8px 16px" }}>
          Try again
        </button>
      </body>
    </html>
  );
}
