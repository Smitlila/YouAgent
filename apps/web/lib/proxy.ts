/**
 * Same-origin proxy from the dashboard to the API (DECISIONS D-012, D-050). The browser only
 * ever talks to this app; the route handler in app/api/v1/[...path] forwards to the API.
 * Everything here is pure so it can be unit-tested; the handler adds the I/O.
 */

/** Request headers forwarded to the API. Everything else (hop-by-hop, host, forwarding) is dropped. */
export const FORWARDED_REQUEST_HEADERS = [
  "accept",
  "content-type",
  "cookie",
  "if-match",
  "idempotency-key",
  "last-event-id",
  "origin",
  "user-agent",
  "x-correlation-id",
  "x-csrf-token",
] as const;

/** Response headers passed back to the browser (`set-cookie` is copied separately, every value). */
export const FORWARDED_RESPONSE_HEADERS = [
  "cache-control",
  "content-disposition",
  "content-type",
  "etag",
  "idempotent-replayed",
  "location",
  "retry-after",
  "x-accel-buffering",
  "x-correlation-id",
] as const;

/** The API rejects bodies over 1 MiB (413); the proxy refuses them before forwarding. */
export const MAX_BODY_BYTES = 1024 * 1024;
/** Ordinary requests; SSE streams are bounded by the API (5 minutes) and the client instead. */
export const REQUEST_TIMEOUT_MS = 60_000;

const DEFAULT_API_ORIGIN = "http://127.0.0.1:8000";
const SEGMENT = /^[A-Za-z0-9._~:@-]{1,200}$/;

/** The API's origin from `YOUAGENT_API_ORIGIN` (read at runtime, so one build runs anywhere). */
export function apiOrigin(env: Record<string, string | undefined> = process.env): string {
  const raw = env.YOUAGENT_API_ORIGIN?.trim() || DEFAULT_API_ORIGIN;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error("YOUAGENT_API_ORIGIN must be an absolute http(s) URL.");
  }
  if (!["http:", "https:"].includes(url.protocol) || url.pathname !== "/" || url.search) {
    throw new Error("YOUAGENT_API_ORIGIN must be an origin like http://api:8000 (no path).");
  }
  return url.origin;
}

/**
 * The upstream URL for `/api/v1/<segments>?<search>`, or null when a segment is unsafe
 * (empty, `.`/`..`, or characters outside the API's path alphabet). Next.js has already
 * decoded the segments, so an encoded slash or dot-dot shows up here and is refused.
 */
export function upstreamUrl(
  origin: string,
  segments: readonly string[],
  search: string,
): string | null {
  if (segments.length === 0 || segments.length > 12) return null;
  for (const segment of segments) {
    if (!SEGMENT.test(segment) || segment === "." || segment === "..") return null;
  }
  const query = search.startsWith("?") ? search : search ? `?${search}` : "";
  return `${origin}/api/v1/${segments.join("/")}${query}`;
}

export function forwardRequestHeaders(source: Headers): Headers {
  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = source.get(name);
    if (value !== null) headers.set(name, value);
  }
  return headers;
}

export function forwardResponseHeaders(source: Headers): Headers {
  const headers = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = source.get(name);
    if (value !== null) headers.set(name, value);
  }
  for (const cookie of source.getSetCookie()) headers.append("set-cookie", cookie);
  return headers;
}

export function isEventStream(segments: readonly string[], accept: string | null): boolean {
  return segments.at(-1) === "events" || (accept ?? "").includes("text/event-stream");
}

/** The API's error envelope, for failures that happen in the proxy itself. */
export function proxyErrorBody(code: string, message: string): string {
  return JSON.stringify({ error: { code, message, details: null, correlation_id: null } });
}

/**
 * Reads a request body up to `limit` bytes. Returns null as soon as the body is larger, so a
 * huge (or endless) chunked upload is never buffered whole.
 */
export async function readBodyLimited(
  body: ReadableStream<Uint8Array> | null,
  limit: number = MAX_BODY_BYTES,
): Promise<Uint8Array<ArrayBuffer> | null> {
  if (body === null) return new Uint8Array(0);
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const out = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}
