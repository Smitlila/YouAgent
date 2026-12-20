import { describe, expect, it } from "vitest";

import { isValidIdempotencyKey, newIdempotencyKey } from "./idempotency";

describe("idempotency keys", () => {
  it("are unique and use only the allowed alphabet", () => {
    const a = newIdempotencyKey("brief");
    const b = newIdempotencyKey("brief");
    expect(a).not.toBe(b);
    expect(a.startsWith("brief:")).toBe(true);
    expect(isValidIdempotencyKey(a)).toBe(true);
  });
  it("refuse a purpose outside the alphabet", () => {
    expect(() => newIdempotencyKey("bad key")).toThrow(/Invalid idempotency key/);
    expect(isValidIdempotencyKey("")).toBe(false);
    expect(isValidIdempotencyKey("x".repeat(129))).toBe(false);
  });
});
