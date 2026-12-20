/**
 * Where to go after signing in. Only same-site paths are accepted, so a crafted
 * `?next=https://evil.example` or `//evil.example` link can never redirect off the app.
 */
export function safeNext(value: string | null | undefined, fallback = "/"): string {
  if (!value || value.length > 512) return fallback;
  if (!value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) return fallback;
  if (/[\u0000-\u001f]/.test(value) || value.startsWith("/login") || value.startsWith("/api/")) {
    return fallback;
  }
  return value;
}
