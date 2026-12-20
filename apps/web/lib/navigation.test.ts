import { describe, expect, it } from "vitest";

import { safeNext } from "./navigation";

describe("safeNext", () => {
  it.each([
    ["/queue", "/queue"],
    ["/onboarding?step=2", "/onboarding?step=2"],
    [null, "/"],
    ["", "/"],
    ["https://evil.example", "/"],
    ["//evil.example", "/"],
    ["/\\evil.example", "/"],
    ["/login", "/"],
    ["/api/v1/auth/logout", "/"],
    ["/queue\nSet-Cookie", "/"],
    ["/" + "a".repeat(600), "/"],
  ])("%j → %s", (input, expected) => {
    expect(safeNext(input)).toBe(expected);
  });
  it("uses the given fallback", () => {
    expect(safeNext("http://x", "/assistant")).toBe("/assistant");
  });
});
