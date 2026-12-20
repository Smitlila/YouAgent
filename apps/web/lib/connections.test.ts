import { describe, expect, it } from "vitest";

import {
  type ProviderUse,
  categoryLabel,
  providerState,
  summarizeProviders,
  youtubeState,
} from "./connections";

const provider = (overrides: Partial<ProviderUse> = {}): ProviderUse => ({
  category: "llm",
  provider: "mock-llm",
  tier: "mock",
  model: "mock-1",
  enabled: true,
  reason: null,
  ...overrides,
});

describe("providerState", () => {
  it("describes ready providers by tier", () => {
    expect(providerState(provider())).toEqual({ kind: "ready", text: "Ready (test output only)" });
    expect(providerState(provider({ tier: "local" })).text).toMatch(/free/);
    expect(providerState(provider({ tier: "paid" })).text).toMatch(/budget-checked/);
  });

  it("turns a missing key into an actionable fix without showing a value", () => {
    const state = providerState(
      provider({
        tier: "paid",
        enabled: false,
        reason: "The API key variable ANTHROPIC_API_KEY is not set.",
      }),
    );
    expect(state).toEqual({
      kind: "disabled",
      text: "The API key variable ANTHROPIC_API_KEY is not set.",
      fix: "Add ANTHROPIC_API_KEY to the .env file, then restart YouAgent (make up). The key is never shown here.",
    });
  });

  it("explains live mode and unknown reasons", () => {
    const live = providerState(
      provider({ enabled: false, reason: "Live mode is off (YOUAGENT_LIVE_MODE=false)." }),
    );
    expect(live.kind === "disabled" && live.fix).toMatch(/enable live mode/);
    const other = providerState(provider({ enabled: false, reason: null }));
    expect(other).toMatchObject({ kind: "disabled", text: "This provider is turned off." });
    expect(other.kind === "disabled" && other.fix).toMatch(/providers.yaml/);
  });
});

describe("summaries and labels", () => {
  it("counts providers", () => {
    expect(
      summarizeProviders([
        provider(),
        provider({ tier: "paid", enabled: false }),
        provider({ tier: "paid" }),
        provider({ tier: "local" }),
      ]),
    ).toEqual({ total: 4, ready: 3, mock: 1, paid: 1 });
  });
  it("labels categories", () => {
    expect(categoryLabel("tts").label).toBe("Narration");
    expect(categoryLabel("new")).toEqual({ label: "new", purpose: "" });
  });
  it("explains every YouTube status", () => {
    expect(youtubeState("not_connected").detail).toMatch(/M6/);
    expect(youtubeState("connected").tone).toBe("success");
    expect(youtubeState("error").tone).toBe("danger");
    expect(youtubeState("revoked").tone).toBe("warning");
  });
});
