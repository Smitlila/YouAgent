/** The CSRF token the API sets in the readable `ya_csrf` cookie at login (D-012). */
export const CSRF_COOKIE = "ya_csrf";
export const CSRF_HEADER = "X-CSRF-Token";

/** Reads one cookie from a `document.cookie`-style string. */
export function readCookie(name: string, cookieString: string): string | null {
  for (const part of cookieString.split(";")) {
    const index = part.indexOf("=");
    if (index === -1) continue;
    if (part.slice(0, index).trim() !== name) continue;
    const raw = part.slice(index + 1).trim();
    try {
      return decodeURIComponent(raw);
    } catch {
      return raw;
    }
  }
  return null;
}

export function csrfToken(): string | null {
  if (typeof document === "undefined") return null;
  return readCookie(CSRF_COOKIE, document.cookie);
}
