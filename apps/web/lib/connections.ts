/**
 * Connection status in plain language (spec §02: providers and YouTube are connected
 * separately, with status and actionable errors). Provider keys live only in `.env`; the UI
 * shows whether a provider is usable, never a key (D-013).
 */
import type { Schemas } from "@youagent/contracts";

export type ProviderUse = Schemas["ProviderOut"];

export const CATEGORY_LABELS: Record<string, { label: string; purpose: string }> = {
  llm: { label: "Writing", purpose: "Research notes, scripts and storyboards" },
  search: { label: "Research search", purpose: "Finding and citing sources" },
  image: { label: "Images", purpose: "Still visuals for scenes" },
  video: { label: "Video clips", purpose: "Generated motion for scenes" },
  tts: { label: "Narration", purpose: "The voice-over" },
  transcription: { label: "Caption timing", purpose: "Word timings for captions" },
};

export function categoryLabel(category: string): { label: string; purpose: string } {
  return CATEGORY_LABELS[category] ?? { label: category, purpose: "" };
}

export type ProviderState =
  { kind: "ready"; text: string } | { kind: "disabled"; text: string; fix: string };

/** Whether a provider can be used, and if not, exactly what to do about it. */
export function providerState(provider: ProviderUse): ProviderState {
  if (provider.enabled) {
    const text =
      provider.tier === "mock"
        ? "Ready (test output only)"
        : provider.tier === "local"
          ? "Ready (runs on this computer, free)"
          : "Ready (paid: every call is budget-checked)";
    return { kind: "ready", text };
  }
  const reason = provider.reason ?? "This provider is turned off.";
  const keyMatch = /variable ([A-Z][A-Z0-9_]{2,63}) is not set/.exec(reason);
  let fix: string;
  if (keyMatch) {
    fix = `Add ${keyMatch[1]} to the .env file, then restart YouAgent (make up). The key is never shown here.`;
  } else if (reason.includes("YOUAGENT_LIVE_MODE")) {
    fix =
      "Real providers stay off until you choose to enable live mode. Nothing is charged meanwhile.";
  } else {
    fix = "Check config/providers.yaml and the logs (make logs).";
  }
  return { kind: "disabled", text: reason, fix };
}

export interface ProvidersSummary {
  total: number;
  ready: number;
  mock: number;
  paid: number;
}

export function summarizeProviders(providers: readonly ProviderUse[]): ProvidersSummary {
  return {
    total: providers.length,
    ready: providers.filter((p) => p.enabled).length,
    mock: providers.filter((p) => p.tier === "mock").length,
    paid: providers.filter((p) => p.tier === "paid" && p.enabled).length,
  };
}

export interface YouTubeState {
  label: string;
  tone: "neutral" | "success" | "warning" | "danger";
  detail: string;
}

/** The channel's YouTube connection. Connecting (OAuth) arrives in M6. */
export function youtubeState(status: string): YouTubeState {
  switch (status) {
    case "connected":
      return {
        label: "Connected",
        tone: "success",
        detail: "Uploads go to your channel as private videos first.",
      };
    case "error":
      return {
        label: "Connection error",
        tone: "danger",
        detail: "YouTube rejected the connection. Reconnect the channel.",
      };
    case "revoked":
      return {
        label: "Access revoked",
        tone: "warning",
        detail: "Access was withdrawn in your Google account. Reconnect to publish.",
      };
    default:
      return {
        label: "Not connected",
        tone: "neutral",
        detail:
          "Connecting your YouTube channel arrives in milestone M6 (Google sign-in, private uploads first). Until then nothing can be published.",
      };
  }
}
