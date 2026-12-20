import { expect, test } from "@playwright/test";

import {
  ONBOARDING,
  PROMPT,
  expectProfileSaved,
  runCards,
  waitForStatus,
  watchEventStreams,
} from "./support/flow";
import { credentials, resetStack } from "./support/stack";

test.beforeAll(() => resetStack());

test("login → onboarding → assistant creates 2 runs → live progress → cancel one → the other completes", async ({
  page,
}) => {
  const { email, password } = credentials();
  const streams = watchEventStreams(page);

  await test.step("sign in", async () => {
    await page.goto("/");
    await expect(page).toHaveURL(/\/login\?next=%2F$/);
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Sign in" }).click();
    // A new owner has no channel: onboarding starts automatically.
    await expect(page).toHaveURL(/\/onboarding$/);
    await expect(
      page.getByRole("heading", { level: 1, name: "Set up your channel" }),
    ).toBeVisible();
  });

  const save = () => page.getByRole("button", { name: "Save and continue" }).click();
  const onStep = (title: string) =>
    expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();

  await test.step("onboarding: every spec §02 field", async () => {
    await onStep("Channel");
    await page.getByLabel("Channel name").fill(ONBOARDING.channel);
    await save();

    await onStep("Audience");
    await save(); // the niche is required: YouAgent never assumes one
    await expect(page.getByText("Choose a niche: YouAgent never assumes one.")).toBeVisible();
    await page.getByLabel("Niche").fill(ONBOARDING.niche);
    await page.getByLabel("Audience").fill(ONBOARDING.audience);
    await page.getByLabel("Language").selectOption("en");
    await page.getByLabel("Tone").fill(ONBOARDING.tone);
    await save();

    await onStep("Look and voice");
    await page.getByRole("radio", { name: /Cinematic/ }).click();
    await page.getByLabel("Accent colour").fill(ONBOARDING.accent);
    await page.getByLabel("Narration voice").selectOption("default");
    await page.getByLabel("Voice style").fill(ONBOARDING.voiceStyle);
    await save();

    await onStep("Schedule");
    await page.getByLabel("Video length (seconds)").fill(ONBOARDING.seconds);
    await page.getByLabel("Videos per day").fill(ONBOARDING.perDay);
    await page.getByLabel("Time zone").selectOption("Europe/London");
    await save();

    await onStep("Guardrails");
    await page.getByLabel("Add a topic to avoid").fill(ONBOARDING.topics[0]);
    await page.getByLabel("Add a topic to avoid").press("Enter");
    await page.getByLabel("Add a topic to avoid").fill(ONBOARDING.topics[1]);
    await page.getByRole("button", { name: "Add topic" }).click();
    await expect(
      page.getByRole("list", { name: "Prohibited topics" }).getByRole("listitem"),
    ).toHaveCount(2);
    await save();

    await onStep("Budget and approvals");
    await page.getByLabel("Monthly budget (USD)").fill(ONBOARDING.monthly);
    await page.getByLabel("Budget per video (USD)").fill("500");
    await save(); // more per video than per month is refused
    await expect(
      page.getByText("A single video cannot be allowed more than the monthly budget."),
    ).toBeVisible();
    await page.getByLabel("Budget per video (USD)").fill(ONBOARDING.perVideo);
    await page
      .getByLabel("Approve spending automatically up to (USD per video)")
      .fill(ONBOARDING.autoApprove);
    await expect(page.getByText("Publishing approval: always required")).toBeVisible();
    await save();

    await onStep("Connections");
    await expect(page.getByRole("heading", { name: "AI providers" })).toBeVisible();
    await expect(page.locator("[data-mock-badge]").first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "YouTube channel" })).toBeVisible();
    await expect(page.getByText("Not connected", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Connect YouTube" })).toBeDisabled();
    await page.getByRole("button", { name: "Finish setup" }).click();
    await expect(page).toHaveURL(/\/assistant$/);
    await expectProfileSaved(page.request);
  });

  await test.step("assistant: prompt → brief preview → cost → confirm", async () => {
    await page.getByLabel("Your request").fill(PROMPT);
    await page.getByRole("button", { name: "Preview brief" }).click();
    const preview = page.getByRole("region", { name: "Brief preview" });
    await expect(preview).toBeVisible();
    await expect(preview.getByText("Not started")).toBeVisible();
    await expect(preview.getByText("$0.00")).toBeVisible(); // every provider is a free mock
    await expect(preview.locator("[data-mock-badge]")).toBeVisible();
    await preview.getByRole("button", { name: "Create 2 videos" }).click();
    await expect(preview.getByText("Started 2 videos")).toBeVisible();
    await preview.getByRole("link", { name: "Watch progress in the queue" }).click();
    await expect(page).toHaveURL(/\/queue$/);
  });

  await test.step("queue: two live runs, cancel one, the other completes", async () => {
    await expect(runCards(page)).toHaveCount(2);
    const second = runCards(page).filter({ hasText: "video 2 of its brief" });
    const first = runCards(page).filter({ hasText: "video 1 of its brief" });
    await expect(first.getByText("Live", { exact: true })).toBeVisible();
    await expect(first.getByRole("progressbar")).toBeVisible();

    await second.getByRole("button", { name: /^Cancel run/ }).click();
    const dialog = page.getByRole("alertdialog", { name: "Cancel this run?" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel run" }).click();
    await expect(dialog).toBeHidden();
    await expect(second).toHaveAttribute("data-status", "canceled");
    await expect(second.getByText("Canceled", { exact: true })).toBeVisible();

    const seen = await waitForStatus(first, "awaiting_publish_approval", 8 * 60_000);
    test.info().annotations.push({ type: "statuses seen live", description: seen.join(" → ") });
    expect(seen.length).toBeGreaterThanOrEqual(3); // progress arrived without a reload
    await expect(first.getByText("Ready for review", { exact: true })).toBeVisible();
    await expect(first.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
    await expect(second).toHaveAttribute("data-status", "canceled");
  });

  // The live progress came over server-sent events through the same-origin proxy.
  const ok = streams.filter((s) => s.status === 200 && s.type.startsWith("text/event-stream"));
  expect(ok.length).toBeGreaterThan(0);
});
