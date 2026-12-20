import { describe, expect, it } from "vitest";

import {
  type Profile,
  type SetupForm,
  STEPS,
  dedupeTopics,
  missingSetup,
  profileToForm,
  stepPatch,
  validateStep,
} from "./onboarding";

const profile = (overrides: Partial<Profile> = {}): Profile => ({
  id: "p1",
  channel_id: "c1",
  revision: 1,
  niche: null,
  audience: null,
  language: "en",
  tone: null,
  visual_identity: {},
  voice: {},
  target_seconds: 45,
  frequency_per_day: 2,
  timezone: "UTC",
  prohibited_topics: [],
  approval_policy: {
    schema_version: 1,
    spend_auto_approve_micro_usd: 0,
    require_publish_approval: true,
  },
  monthly_budget_micro_usd: 150_000_000,
  per_run_budget_micro_usd: 5_000_000,
  updated_at: "2026-12-19T10:00:00Z",
  ...overrides,
});

const form = (overrides: Partial<SetupForm> = {}): SetupForm => ({
  ...profileToForm(profile(), "Science Daily", "Europe/London"),
  ...overrides,
});

describe("steps", () => {
  it("cover every spec §02 onboarding field", () => {
    expect(STEPS.map((s) => s.key)).toEqual([
      "channel",
      "audience",
      "style",
      "schedule",
      "guardrails",
      "budget",
      "connections",
    ]);
    const keys = Object.keys(form());
    for (const field of [
      "niche",
      "audience",
      "language",
      "tone",
      "visualStyle",
      "voice",
      "targetSeconds",
      "frequencyPerDay",
      "timezone",
      "prohibitedTopics",
      "monthlyBudget",
      "spendAutoApprove",
    ]) {
      expect(keys).toContain(field);
    }
  });
});

describe("profileToForm", () => {
  it("uses defaults for a new channel and suggests the browser time zone", () => {
    const f = profileToForm(null, "", "Asia/Tokyo");
    expect(f).toMatchObject({
      language: "en",
      targetSeconds: "45",
      frequencyPerDay: "2",
      timezone: "Asia/Tokyo",
      monthlyBudget: "150",
      perRunBudget: "5",
      spendAutoApprove: "0",
      voice: "default",
    });
    expect(profileToForm(profile(), "x", "Asia/Tokyo").timezone).toBe("Asia/Tokyo");
  });

  it("keeps an edited profile's values", () => {
    const f = profileToForm(
      profile({
        revision: 4,
        niche: "Space",
        timezone: "UTC",
        visual_identity: { style: "bold", accent_color: "#112233" },
        voice: { voice: "default", style: "calm" },
        approval_policy: { spend_auto_approve_micro_usd: 1_500_000 },
      }),
      "Channel",
      "Asia/Tokyo",
    );
    expect(f).toMatchObject({
      niche: "Space",
      timezone: "UTC",
      visualStyle: "bold",
      accentColor: "#112233",
      voiceStyle: "calm",
      spendAutoApprove: "1.5",
    });
  });
});

describe("validateStep", () => {
  it("requires a channel name and a niche (never assumed)", () => {
    expect(validateStep("channel", form({ channelName: "  " }))).toEqual({
      ok: false,
      errors: { channelName: "Give the channel a name." },
    });
    const result = validateStep("audience", form({ niche: "" }));
    expect(result.ok).toBe(false);
    if (!result.ok) expect(result.errors.niche).toMatch(/never assumes/);
    expect(validateStep("audience", form({ niche: "Science", language: "english" })).ok).toBe(
      false,
    );
    expect(validateStep("audience", form({ niche: "Science" })).ok).toBe(true);
  });

  it("checks style, colour and voice", () => {
    expect(validateStep("style", form({ visualStyle: "cinematic", accentColor: "red" })).ok).toBe(
      false,
    );
    expect(validateStep("style", form({ visualStyle: "cinematic", accentColor: "" })).ok).toBe(
      true,
    );
    expect(validateStep("style", form({ visualStyle: "" })).ok).toBe(false);
  });

  it("bounds the schedule like the API", () => {
    expect(validateStep("schedule", form({ targetSeconds: "14" })).ok).toBe(false);
    expect(validateStep("schedule", form({ targetSeconds: "181" })).ok).toBe(false);
    expect(validateStep("schedule", form({ targetSeconds: "4.5" })).ok).toBe(false);
    expect(validateStep("schedule", form({ frequencyPerDay: "11" })).ok).toBe(false);
    const ok = validateStep("schedule", form({ targetSeconds: "60", frequencyPerDay: "0" }));
    expect(ok).toEqual({
      ok: true,
      value: { targetSeconds: 60, frequencyPerDay: 0, timezone: "Europe/London" },
    });
  });

  it("names the offending topic", () => {
    const result = validateStep("guardrails", form({ prohibitedTopics: ["ok", "x".repeat(101)] }));
    expect(result).toEqual({
      ok: false,
      errors: { prohibitedTopics: "At most 100 characters per topic. (topic 2)" },
    });
  });

  it("keeps budgets consistent", () => {
    const over = validateStep("budget", form({ monthlyBudget: "10", perRunBudget: "20" }));
    expect(over.ok).toBe(false);
    if (!over.ok) expect(over.errors.perRunBudget).toMatch(/monthly budget/);
    const auto = validateStep("budget", form({ perRunBudget: "5", spendAutoApprove: "6" }));
    if (!auto.ok) expect(auto.errors.spendAutoApprove).toMatch(/per-video/);
    expect(validateStep("budget", form({ monthlyBudget: "-1" })).ok).toBe(false);
    expect(validateStep("budget", form({ spendAutoApprove: "1001" })).ok).toBe(false);
    expect(validateStep("budget", form()).ok).toBe(true);
  });
});

describe("stepPatch", () => {
  it("sends only what changed", () => {
    const p = profile();
    expect(stepPatch("audience", form(), p)).toEqual({ niche: "" });
    expect(stepPatch("audience", form({ niche: " Space ", tone: "  " }), p)).toEqual({
      niche: "Space",
    });
    expect(
      stepPatch(
        "audience",
        form({ niche: "Space", audience: "Teens", language: "es", tone: "Witty" }),
        p,
      ),
    ).toEqual({
      niche: "Space",
      audience: "Teens",
      language: "es",
      tone: "Witty",
    });
    expect(stepPatch("schedule", form({ timezone: "UTC" }), p)).toEqual({});
    expect(stepPatch("schedule", form({ targetSeconds: "30" }), p)).toEqual({
      target_seconds: 30,
      timezone: "Europe/London",
    });
  });

  it("clears optional text with null", () => {
    expect(
      stepPatch(
        "audience",
        form({ niche: "Space", audience: "" }),
        profile({ niche: "Space", audience: "Teens" }),
      ),
    ).toEqual({ audience: null });
  });

  it("merges maps instead of dropping unknown keys", () => {
    const p = profile({
      visual_identity: { style: "bold", palette: "warm", accent_color: "#000000" },
      voice: { voice: "default", speed: 1 },
    });
    const patch = stepPatch(
      "style",
      form({ visualStyle: "minimal", accentColor: "#abcdef", voiceStyle: "calm" }),
      p,
    );
    expect(patch).toEqual({
      visual_identity: { style: "minimal", palette: "warm", accent_color: "#ABCDEF" },
      voice: { voice: "default", speed: 1, style: "calm" },
    });
    const cleared = stepPatch(
      "style",
      form({ visualStyle: "bold", accentColor: "", voiceStyle: "" }),
      p,
    );
    expect(cleared).toEqual({ visual_identity: { style: "bold", palette: "warm" } });
  });

  it("dedupes topics and writes the approval policy with publish approval always on", () => {
    expect(
      stepPatch(
        "guardrails",
        form({ prohibitedTopics: ["Politics", " politics ", "", "Gambling"] }),
        profile(),
      ),
    ).toEqual({
      prohibited_topics: ["Politics", "Gambling"],
    });
    expect(stepPatch("budget", form({ spendAutoApprove: "2.5" }), profile())).toEqual({
      approval_policy: {
        schema_version: 1,
        spend_auto_approve_micro_usd: 2_500_000,
        require_publish_approval: true,
      },
    });
    expect(stepPatch("budget", form(), profile())).toEqual({});
  });
});

describe("helpers", () => {
  it("dedupeTopics keeps the first spelling", () => {
    expect(dedupeTopics(["A", "a", " b ", "B", ""])).toEqual(["A", "b"]);
  });
  it("missingSetup lists unchosen essentials", () => {
    expect(missingSetup(null)).toEqual(["channel profile"]);
    expect(missingSetup(profile())).toEqual(["niche", "visual style"]);
    expect(missingSetup(profile({ niche: "Space", visual_identity: { style: "bold" } }))).toEqual(
      [],
    );
  });
});
