import { describe, expect, it } from "vitest";

import {
  type BriefCreate,
  briefToForm,
  costView,
  defaultSource,
  formToBrief,
  isoToLocalInput,
} from "./brief";

const base: BriefCreate = {
  channel_id: "c1",
  prompt: "Two science Shorts about octopuses",
  niche: "Science",
  language: "en",
  target_seconds: 45,
  count: 2,
  style: "cinematic",
  budget_limit_micro_usd: 5_000_000,
  deadline: null,
  approval_policy: null,
};

describe("briefToForm / formToBrief", () => {
  it("round-trips a parsed brief", () => {
    const form = briefToForm(base);
    expect(form).toMatchObject({ count: "2", targetSeconds: "45", budgetCap: "5", deadline: "" });
    expect(formToBrief(form, base)).toEqual({ ok: true, brief: base });
  });

  it("applies edits and clears empty optionals", () => {
    const result = formToBrief(
      { ...briefToForm(base), count: "3", style: "", niche: " ", budgetCap: "" },
      base,
    );
    expect(result).toEqual({
      ok: true,
      brief: { ...base, count: 3, style: null, niche: null, budget_limit_micro_usd: null },
    });
  });

  it("validates against the API's limits", () => {
    const bad = formToBrief(
      {
        ...briefToForm(base),
        count: "11",
        targetSeconds: "10",
        budgetCap: "2000",
        prompt: "a",
        language: "xx-yy",
      },
      base,
    );
    expect(bad.ok).toBe(false);
    if (!bad.ok) {
      expect(Object.keys(bad.errors).sort()).toEqual([
        "budgetCap",
        "count",
        "language",
        "prompt",
        "targetSeconds",
      ]);
    }
    const notNumber = formToBrief({ ...briefToForm(base), count: "two" }, base);
    expect(notNumber.ok).toBe(false);
  });

  it("handles deadlines in local time and refuses the past", () => {
    const now = new Date("2026-12-19T10:00:00Z");
    const future = formToBrief({ ...briefToForm(base), deadline: "2027-01-02T09:30" }, base, now);
    expect(future.ok).toBe(true);
    if (future.ok)
      expect(new Date(future.brief.deadline!).getTime()).toBe(
        new Date("2027-01-02T09:30").getTime(),
      );
    const past = formToBrief({ ...briefToForm(base), deadline: "2020-01-01T00:00" }, base, now);
    expect(past).toEqual({
      ok: false,
      errors: { deadline: "The deadline must be in the future." },
    });
    const junk = formToBrief({ ...briefToForm(base), deadline: "not-a-date" }, base, now);
    expect(junk.ok).toBe(false);
  });

  it("formats ISO timestamps for datetime-local", () => {
    const iso = new Date(2027, 0, 2, 9, 5).toISOString();
    expect(isoToLocalInput(iso)).toBe("2027-01-02T09:05");
    expect(isoToLocalInput(null)).toBe("");
    expect(isoToLocalInput("garbage")).toBe("");
  });
});

describe("costView", () => {
  it("is $0 only when every provider is free", () => {
    expect(costView(0, 0)).toMatchObject({ kind: "free", label: "$0.00" });
  });
  it("explains a later quote and the approval threshold", () => {
    expect(costView(null, 0).detail).toMatch(/every paid step waits for your approval/);
    expect(costView(null, 2_000_000).detail).toMatch(/above \$2\.00 per video/);
    expect(costView(undefined, undefined).kind).toBe("quoted_later");
  });
});

describe("defaultSource", () => {
  it("explains where each assumed value came from", () => {
    const used = [
      "count",
      "niche",
      "style",
      "language",
      "target_seconds",
      "budget_limit",
      "deadline",
      "other",
    ];
    expect(defaultSource("niche", used)).toBe("from channel setup");
    expect(defaultSource("target_seconds", used)).toBe("from channel setup");
    expect(defaultSource("count", used)).toBe("default");
    expect(defaultSource("budget_limit", used)).toBe("no extra cap");
    expect(defaultSource("deadline", used)).toBe("none");
    expect(defaultSource("other", used)).toBe("default");
    expect(defaultSource("niche", [])).toBeNull();
  });
});
