import { describe, expect, it } from "vitest";

import {
  ApiError,
  describeError,
  fieldProblems,
  formatWait,
  networkError,
  parseRetryAfter,
  toApiError,
} from "./errors";

const envelope = (code: string, message: string, details: unknown = null) => ({
  error: { code, message, details, correlation_id: "corr-1" },
});

describe("toApiError", () => {
  it("reads the API envelope", () => {
    const error = toApiError(409, envelope("stale_revision", "Old.", { current_revision: 3 }));
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("stale_revision");
    expect(error.status).toBe(409);
    expect(error.details).toEqual({ current_revision: 3 });
    expect(error.correlationId).toBe("corr-1");
  });

  it("handles a body without an envelope and reads headers", () => {
    const headers = new Headers({ "retry-after": "90", "x-correlation-id": "h-1" });
    const error = toApiError(502, "<html>", headers);
    expect(error.code).toBe("unexpected_response");
    expect(error.correlationId).toBe("h-1");
    expect(error.retryAfterSeconds).toBe(90);
  });
});

describe("parseRetryAfter", () => {
  it("accepts delta-seconds only", () => {
    expect(parseRetryAfter("120")).toBe(120);
    expect(parseRetryAfter("Wed, 21 Oct 2026 07:28:00 GMT")).toBeNull();
    expect(parseRetryAfter(null)).toBeNull();
  });
});

describe("networkError", () => {
  it("distinguishes an abort from an unreachable server", () => {
    expect(networkError(new TypeError("fetch failed")).message).toMatch(/could not be reached/);
    expect(networkError(new DOMException("x", "AbortError")).message).toMatch(/cancelled/);
  });
});

describe("fieldProblems", () => {
  it("lists validation problems without the location prefix", () => {
    const error = toApiError(
      422,
      envelope("validation_error", "Request validation failed.", {
        errors: [
          { loc: ["body", "niche"], msg: "too long", type: "x" },
          { loc: ["query", "limit"], msg: "bad", type: "y" },
          { loc: [], type: "z" },
          "junk",
        ],
      }),
    );
    expect(fieldProblems(error)).toEqual([
      { field: "niche", message: "too long" },
      { field: "limit", message: "bad" },
      { field: "request", message: "Invalid value." },
    ]);
    expect(fieldProblems(new Error("x"))).toEqual([]);
    expect(
      fieldProblems(toApiError(422, envelope("validation_error", "x", { fields: ["a"] }))),
    ).toEqual([]);
  });
});

describe("describeError", () => {
  it.each([
    ["unauthenticated", "Signed out"],
    ["forbidden", "Not allowed"],
    ["not_found", "Not found"],
    ["stale_revision", "Changed elsewhere"],
    ["budget_exceeded", "Over budget"],
    ["service_unavailable", "YouAgent is unavailable"],
    ["conflict", "Not possible right now"],
    ["invalid_transition", "Not possible right now"],
    ["provider_disabled", "Provider not available"],
    ["internal_error", "Something went wrong"],
  ])("%s → %s", (code, title) => {
    expect(describeError(toApiError(400, envelope(code, "m"))).title).toBe(title);
  });

  it("explains rate limits with the wait time", () => {
    const limited = toApiError(
      429,
      envelope("rate_limited", "Slow down."),
      new Headers({ "retry-after": "300" }),
    );
    expect(describeError(limited).action).toBe("Wait 5 minutes before trying again.");
    expect(describeError(toApiError(429, envelope("rate_limited", "x"))).action).toMatch(
      /few minutes/,
    );
  });

  it("summarises validation problems", () => {
    const error = toApiError(
      422,
      envelope("validation_error", "x", { errors: [{ loc: ["body", "count"], msg: "too big" }] }),
    );
    expect(describeError(error).message).toBe("count: too big");
    expect(
      describeError(
        toApiError(422, envelope("validation_error", "Nothing to change.", { fields: [] })),
      ).message,
    ).toBe("Nothing to change.");
  });

  it("handles non-API errors", () => {
    expect(describeError(new Error("boom")).message).toBe("boom");
    expect(describeError("weird").message).toBe("An unexpected error occurred.");
  });
});

describe("formatWait", () => {
  it("uses seconds then minutes", () => {
    expect(formatWait(1)).toBe("1 second");
    expect(formatWait(45)).toBe("45 seconds");
    expect(formatWait(60)).toBe("1 minute");
    expect(formatWait(61)).toBe("2 minutes");
  });
});
