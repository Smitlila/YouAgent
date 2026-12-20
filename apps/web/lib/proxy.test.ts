import { describe, expect, it } from "vitest";

import {
  apiOrigin,
  forwardRequestHeaders,
  forwardResponseHeaders,
  isEventStream,
  proxyErrorBody,
  readBodyLimited,
  upstreamUrl,
} from "./proxy";

describe("apiOrigin", () => {
  it("defaults to the local API", () => {
    expect(apiOrigin({})).toBe("http://127.0.0.1:8000");
  });
  it("accepts an origin", () => {
    expect(apiOrigin({ YOUAGENT_API_ORIGIN: "http://api:8000" })).toBe("http://api:8000");
    expect(apiOrigin({ YOUAGENT_API_ORIGIN: "http://api:8000/" })).toBe("http://api:8000");
  });
  it.each(["ftp://api", "http://api:8000/v1", "http://api:8000/?x=1", "not a url"])(
    "rejects %s",
    (value) => {
      expect(() => apiOrigin({ YOUAGENT_API_ORIGIN: value })).toThrow(/YOUAGENT_API_ORIGIN/);
    },
  );
});

describe("upstreamUrl", () => {
  const origin = "http://api:8000";
  it("joins safe segments and keeps the query", () => {
    expect(upstreamUrl(origin, ["runs", "0190-abc", "events"], "?after=3")).toBe(
      "http://api:8000/api/v1/runs/0190-abc/events?after=3",
    );
    expect(upstreamUrl(origin, ["runs"], "status=queued")).toBe(
      "http://api:8000/api/v1/runs?status=queued",
    );
    expect(upstreamUrl(origin, ["health"], "")).toBe("http://api:8000/api/v1/health");
  });
  it.each([
    [[]],
    [[".."]],
    [["."]],
    [["runs", "a/b"]],
    [["runs", ""]],
    [["runs", "x y"]],
    [Array(13).fill("a")],
  ])("refuses %j", (segments) => {
    expect(upstreamUrl(origin, segments, "")).toBeNull();
  });
});

describe("header forwarding", () => {
  it("forwards only allow-listed request headers", () => {
    const source = new Headers({
      cookie: "ya_session=s",
      "x-csrf-token": "t",
      "if-match": '"r2"',
      host: "evil",
      "x-forwarded-for": "1.2.3.4",
      connection: "keep-alive",
      authorization: "Bearer x",
    });
    const out = forwardRequestHeaders(source);
    expect(out.get("cookie")).toBe("ya_session=s");
    expect(out.get("x-csrf-token")).toBe("t");
    expect(out.get("if-match")).toBe('"r2"');
    expect(out.get("host")).toBeNull();
    expect(out.get("x-forwarded-for")).toBeNull();
    expect(out.get("authorization")).toBeNull();
  });

  it("keeps every Set-Cookie and drops unknown response headers", () => {
    const source = new Headers();
    source.append("set-cookie", "ya_session=a; HttpOnly");
    source.append("set-cookie", "ya_csrf=b");
    source.set("etag", '"r4"');
    source.set("server", "uvicorn");
    source.set("content-type", "application/json");
    const out = forwardResponseHeaders(source);
    expect(out.getSetCookie()).toEqual(["ya_session=a; HttpOnly", "ya_csrf=b"]);
    expect(out.get("etag")).toBe('"r4"');
    expect(out.get("server")).toBeNull();
  });
});

describe("isEventStream and errors", () => {
  it("detects SSE requests", () => {
    expect(isEventStream(["runs", "x", "events"], null)).toBe(true);
    expect(isEventStream(["runs"], "text/event-stream")).toBe(true);
    expect(isEventStream(["runs"], "application/json")).toBe(false);
  });
  it("uses the API's envelope", () => {
    expect(JSON.parse(proxyErrorBody("service_unavailable", "down"))).toEqual({
      error: { code: "service_unavailable", message: "down", details: null, correlation_id: null },
    });
  });
});

describe("readBodyLimited", () => {
  const stream = (...parts: string[]) =>
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const part of parts) controller.enqueue(new TextEncoder().encode(part));
        controller.close();
      },
    });

  it("returns the whole body when it fits", async () => {
    const body = await readBodyLimited(stream("ab", "cd"), 4);
    expect(new TextDecoder().decode(body!)).toBe("abcd");
  });
  it("stops reading as soon as the limit is passed", async () => {
    expect(await readBodyLimited(stream("ab", "cde"), 4)).toBeNull();
  });
  it("treats a missing body as empty", async () => {
    expect(await readBodyLimited(null)).toEqual(new Uint8Array(0));
  });
});
