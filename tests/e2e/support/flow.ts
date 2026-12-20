import { type APIRequestContext, type Locator, type Page, expect } from "@playwright/test";

export const ONBOARDING = {
  channel: "E2E Science Lab",
  niche: "Surprising science facts",
  audience: "Curious teenagers and adults",
  tone: "Curious and upbeat",
  accent: "#7C5CFF",
  voiceStyle: "Warm and clear",
  seconds: "45",
  perDay: "2",
  topics: ["Politics", "Gambling"],
  monthly: "150",
  perVideo: "5",
  autoApprove: "0",
} as const;

export const PROMPT =
  "Create two original science Shorts for tomorrow, using a cinematic style and a $5 total cap.";

/** Every run event stream the page opened, with its HTTP status and content type. */
export function watchEventStreams(page: Page): { url: string; status: number; type: string }[] {
  const seen: { url: string; status: number; type: string }[] = [];
  page.on("response", (response) => {
    if (/\/api\/v1\/runs\/[^/]+\/events/.test(response.url())) {
      seen.push({
        url: response.url(),
        status: response.status(),
        type: response.headers()["content-type"] ?? "",
      });
    }
  });
  return seen;
}

/** Checks, through the API, that onboarding saved every field it asked for. */
export async function expectProfileSaved(request: APIRequestContext): Promise<void> {
  const channels = await (await request.get("/api/v1/channels")).json();
  expect(channels.items).toHaveLength(1);
  expect(channels.items[0].name).toBe(ONBOARDING.channel);
  const profiles = await (
    await request.get(`/api/v1/profiles?channel_id=${channels.items[0].id}`)
  ).json();
  const profile = profiles.items[0];
  expect(profile).toMatchObject({
    niche: ONBOARDING.niche,
    audience: ONBOARDING.audience,
    language: "en",
    tone: ONBOARDING.tone,
    visual_identity: { style: "cinematic", accent_color: ONBOARDING.accent },
    voice: { voice: "default", style: ONBOARDING.voiceStyle },
    target_seconds: 45,
    frequency_per_day: 2,
    timezone: "Europe/London",
    prohibited_topics: [...ONBOARDING.topics],
    monthly_budget_micro_usd: 150_000_000,
    per_run_budget_micro_usd: 5_000_000,
    approval_policy: { spend_auto_approve_micro_usd: 0, require_publish_approval: true },
  });
}

export function runCards(page: Page): Locator {
  return page.locator("[data-run-id]");
}

/**
 * Waits for a run card to reach `status` WITHOUT reloading the page, recording each status it
 * shows on the way: proof that progress arrives live.
 */
export async function waitForStatus(
  card: Locator,
  status: string,
  timeoutMs: number,
): Promise<string[]> {
  const seen: string[] = [];
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const current = await card.getAttribute("data-status");
    if (current && seen.at(-1) !== current) seen.push(current);
    if (current === status) return seen;
    if (current && ["failed", "blocked", "canceled"].includes(current) && current !== status) {
      throw new Error(`Run stopped as ${current} (seen: ${seen.join(" → ")}).`);
    }
    await card.page().waitForTimeout(500);
  }
  throw new Error(
    `Run did not reach ${status} in ${timeoutMs / 1000}s (seen: ${seen.join(" → ")}).`,
  );
}
