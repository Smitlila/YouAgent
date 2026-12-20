import type { NextRequest } from "next/server";

import {
  MAX_BODY_BYTES,
  REQUEST_TIMEOUT_MS,
  apiOrigin,
  forwardRequestHeaders,
  forwardResponseHeaders,
  isEventStream,
  proxyErrorBody,
  readBodyLimited,
  upstreamUrl,
} from "@/lib/proxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

type Context = { params: Promise<{ path: string[] }> };

function errorResponse(status: number, code: string, message: string): Response {
  return new Response(proxyErrorBody(code, message), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

async function proxy(request: NextRequest, context: Context): Promise<Response> {
  const { path } = await context.params;
  const target = upstreamUrl(apiOrigin(), path, request.nextUrl.search);
  if (target === null) return errorResponse(404, "not_found", "No such API route.");

  const streaming = isEventStream(path, request.headers.get("accept"));
  const headers = forwardRequestHeaders(request.headers);

  let body: Uint8Array<ArrayBuffer> | undefined;
  if (request.method !== "GET" && request.method !== "HEAD") {
    const declared = Number(request.headers.get("content-length") ?? "0");
    const limited = declared > MAX_BODY_BYTES ? null : await readBodyLimited(request.body);
    if (limited === null) {
      return errorResponse(413, "payload_too_large", "The request body is larger than 1 MiB.");
    }
    body = limited;
  }

  // Ordinary requests time out; streams end when the browser goes away (or the API closes).
  const signal = streaming
    ? request.signal
    : AbortSignal.any([request.signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)]);

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body,
      redirect: "manual",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "TimeoutError") {
      return errorResponse(504, "service_unavailable", "The YouAgent API took too long to answer.");
    }
    if (request.signal.aborted) return errorResponse(499, "network_error", "Request cancelled.");
    console.error("api_proxy_unreachable", { path: path.join("/") });
    return errorResponse(503, "service_unavailable", "The YouAgent API is not reachable.");
  }

  const responseHeaders = forwardResponseHeaders(upstream.headers);
  if (streaming) responseHeaders.set("cache-control", "no-store");
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}

export { proxy as DELETE, proxy as GET, proxy as PATCH, proxy as POST, proxy as PUT };
