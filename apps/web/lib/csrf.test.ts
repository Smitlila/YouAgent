import { afterEach, describe, expect, it, vi } from "vitest";

import { csrfToken, readCookie } from "./csrf";

describe("readCookie", () => {
  it("finds a cookie among others", () => {
    expect(readCookie("ya_csrf", "a=1; ya_csrf=tok%2Den; b=2")).toBe("tok-en");
  });
  it("returns null when absent and keeps undecodable values raw", () => {
    expect(readCookie("ya_csrf", "a=1; b")).toBeNull();
    expect(readCookie("x", "x=%E0%A4%A")).toBe("%E0%A4%A");
  });
  it("does not match a cookie whose name only ends with the wanted one", () => {
    expect(readCookie("csrf", "ya_csrf=1")).toBeNull();
  });
});

describe("csrfToken", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("is null outside the browser", () => {
    expect(csrfToken()).toBeNull();
  });
  it("reads document.cookie in the browser", () => {
    vi.stubGlobal("document", { cookie: "ya_csrf=abc" });
    expect(csrfToken()).toBe("abc");
  });
});
