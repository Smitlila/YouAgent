import { describe, expect, it } from "vitest";

import { duration, relativeTime } from "./time";

const now = new Date("2026-12-19T12:00:00Z");

describe("relativeTime", () => {
  it.each([
    ["2026-12-19T11:59:30Z", "just now"],
    ["2026-12-19T11:58:00Z", "2 minutes ago"],
    ["2026-12-19T09:00:00Z", "3 hours ago"],
    ["2026-12-18T12:00:00Z", "yesterday"],
    ["2026-12-19T12:05:00Z", "in 5 minutes"],
  ])("%s → %s", (iso, text) => {
    expect(relativeTime(iso, now)).toBe(text);
  });
  it("returns an empty string for junk", () => {
    expect(relativeTime("nope", now)).toBe("");
  });
});

describe("duration", () => {
  it("formats elapsed time", () => {
    expect(duration("2026-12-19T11:59:55Z", "2026-12-19T12:00:00Z")).toBe("5 s");
    expect(duration("2026-12-19T11:58:55Z", "2026-12-19T12:00:00Z")).toBe("1 m 05 s");
    expect(duration("2026-12-19T11:59:00Z", null, now)).toBe("1 m 00 s");
    expect(duration("2026-12-19T12:00:10Z", "2026-12-19T12:00:00Z")).toBe("0 s");
    expect(duration("bad", null, now)).toBe("");
  });
});
