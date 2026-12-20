import { describe, expect, it } from "vitest";

import { formatUsd, microToInput, parseUsd } from "./money";

describe("formatUsd", () => {
  it.each([
    [0, "$0.00"],
    [1_500_000, "$1.50"],
    [150_000_000, "$150.00"],
    [1_234_567_890, "$1,234.56"],
    [3_500, "$0.0035"],
    [10_000, "$0.01"],
    [1, "$0.0001"],
    [-2_000_000, "-$2.00"],
  ])("%d micro-USD → %s", (micro, text) => {
    expect(formatUsd(micro)).toBe(text);
  });

  it("shows a dash for missing values", () => {
    expect(formatUsd(null)).toBe("—");
    expect(formatUsd(undefined)).toBe("—");
    expect(formatUsd(Number.NaN)).toBe("—");
  });
});

describe("parseUsd", () => {
  it.each([
    ["5", 5_000_000],
    ["5.25", 5_250_000],
    ["$1,200.5", 1_200_500_000],
    [" 0 ", 0],
    ["0.000001", 1],
    ["7.", 7_000_000],
  ])("%s → %d", (input, micro) => {
    expect(parseUsd(input)).toEqual({ ok: true, micro });
  });

  it.each([
    ["", "Enter an amount."],
    ["-3", "The amount cannot be negative."],
    ["abc", "Enter an amount like 5 or 5.25."],
    ["1.0000001", "Enter an amount like 5 or 5.25."],
  ])("rejects %j", (input, error) => {
    expect(parseUsd(input)).toEqual({ ok: false, error });
  });

  it("enforces the maximum", () => {
    expect(parseUsd("1001", 1_000_000_000)).toEqual({
      ok: false,
      error: "The most allowed is $1,000.00.",
    });
  });

  it("round-trips through microToInput without floating point drift", () => {
    for (const micro of [0, 1, 5_000_000, 5_250_000, 123_456_789, 150_000_000]) {
      const parsed = parseUsd(microToInput(micro));
      expect(parsed).toEqual({ ok: true, micro });
    }
    expect(microToInput(null)).toBe("");
  });
});
