import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../errors";
import { createApi, etagRevision, unwrap } from "./client";

function fakeFetch(handler: (request: Request) => Response | Promise<Response>) {
  const calls: Request[] = [];
  const impl = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : new Request(input, init);
    calls.push(request.clone());
    return handler(request);
  });
  return { impl: impl as unknown as typeof fetch, calls };
}

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });

describe("createApi", () => {
  it("adds the CSRF token to mutations only", async () => {
    const { impl, calls } = fakeFetch(() => json(200, { items: [], next_cursor: null }));
    const api = createApi({
      baseUrl: "http://web.test",
      fetch: impl,
      readCsrfToken: () => "csrf-1",
    });
    await api.listRuns({ status: ["queued"] });
    await api.cancelRun("run-1", "cancel:abc").catch(() => undefined);
    expect(calls[0]!.headers.get("x-csrf-token")).toBeNull();
    expect(new URL(calls[0]!.url).search).toBe("?limit=50&status=queued");
    expect(calls[1]!.method).toBe("POST");
    expect(calls[1]!.headers.get("x-csrf-token")).toBe("csrf-1");
    expect(calls[1]!.headers.get("idempotency-key")).toBe("cancel:abc");
    expect(new URL(calls[1]!.url).pathname).toBe("/api/v1/runs/run-1/cancel");
  });

  it("sends If-Match with the revision on profile edits", async () => {
    const { impl, calls } = fakeFetch(() => json(200, { id: "p1" }));
    const api = createApi({ baseUrl: "http://web.test", fetch: impl, readCsrfToken: () => null });
    await api.patchProfile("p1", 3, { niche: "Space" });
    expect(calls[0]!.headers.get("if-match")).toBe('"r3"');
    expect(calls[0]!.headers.get("x-csrf-token")).toBeNull();
    expect(await calls[0]!.json()).toEqual({ niche: "Space" });
  });

  it("turns an error envelope into an ApiError", async () => {
    const { impl } = fakeFetch(() =>
      json(409, {
        error: {
          code: "stale_revision",
          message: "Old",
          details: { current_revision: 4 },
          correlation_id: "c",
        },
      }),
    );
    const api = createApi({ baseUrl: "http://web.test", fetch: impl });
    await expect(api.patchProfile("p1", 3, { niche: "x" })).rejects.toMatchObject({
      code: "stale_revision",
      status: 409,
    });
  });

  it("turns a network failure into a network_error", async () => {
    const api = createApi({
      baseUrl: "http://web.test",
      fetch: (async () => {
        throw new TypeError("fetch failed");
      }) as unknown as typeof fetch,
    });
    await expect(api.me()).rejects.toMatchObject({ code: "network_error", status: 0 });
  });

  it("covers the remaining endpoints' paths and methods", async () => {
    const { impl, calls } = fakeFetch(() => json(200, {}));
    const api = createApi({ baseUrl: "http://web.test", fetch: impl, readCsrfToken: () => "t" });
    await api.login({ email: "a@b.c", password: "x" });
    await api.me();
    await api.listChannels();
    await api.createChannel({ name: "C" }, "channel:1");
    await api.patchChannel("c1", { name: "D" });
    await api.listProfiles("c1");
    await api.createProfile({ channel_id: "c1" }, "profile:1");
    await api.providers();
    await api.budget();
    await api.parse({ prompt: "abc" });
    await api.createBrief({ channel_id: "c1", prompt: "abc" }, "brief:1");
    await api.getRun("r1");
    await api.retryRun("r1", "retry:1");
    await api.decideSpend("r1", true, "spend:1");
    const seen = calls.map((c) => `${c.method} ${new URL(c.url).pathname}`);
    expect(seen).toEqual([
      "POST /api/v1/auth/login",
      "GET /api/v1/auth/me",
      "GET /api/v1/channels",
      "POST /api/v1/channels",
      "PATCH /api/v1/channels/c1",
      "GET /api/v1/profiles",
      "POST /api/v1/profiles",
      "GET /api/v1/providers",
      "GET /api/v1/budget",
      "POST /api/v1/assistant/parse",
      "POST /api/v1/briefs",
      "GET /api/v1/runs/r1",
      "POST /api/v1/runs/r1/retry",
      "POST /api/v1/runs/r1/approve-spend",
    ]);
  });

  it("logs out with a 204", async () => {
    const { impl, calls } = fakeFetch(() => new Response(null, { status: 204 }));
    const api = createApi({ baseUrl: "http://web.test", fetch: impl, readCsrfToken: () => "t" });
    await api.logout();
    expect(calls[0]!.headers.get("x-csrf-token")).toBe("t");
  });
});

describe("unwrap and etagRevision", () => {
  it("rethrows ApiErrors untouched", async () => {
    const error = new ApiError({ status: 400, code: "x", message: "m" });
    await expect(unwrap(Promise.reject(error))).rejects.toBe(error);
  });
  it("reads ETag revisions", () => {
    expect(etagRevision(new Response(null, { headers: { etag: '"r12"' } }))).toBe(12);
    expect(etagRevision(new Response(null, { headers: { etag: 'W/"r3"' } }))).toBe(3);
    expect(etagRevision(new Response(null))).toBeNull();
  });
});
