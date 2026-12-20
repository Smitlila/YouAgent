import { expect, test } from "@playwright/test";

import { ONBOARDING, PROMPT, expectProfileSaved, runCards, waitForStatus } from "./support/flow";
import { activate, arrowTo, tabTo, typeInto } from "./support/keyboard";
import { credentials, resetStack } from "./support/stack";

test.beforeAll(() => resetStack());

/**
 * The same flow as 01, operated with the keyboard alone: Tab / Shift+Tab to move, typing,
 * Enter and Space to activate, arrow keys inside radio groups. No mouse clicks at all.
 */
test("keyboard only: login → onboarding → 2 runs → live progress → cancel one → the other completes", async ({
  page,
}) => {
  const { email, password } = credentials();
  const save = () => activate(page, page.getByRole("button", { name: "Save and continue" }));
  const onStep = (title: string) =>
    expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();

  await page.goto("/");
  await expect(page).toHaveURL(/\/login/);
  await typeInto(page, page.getByLabel("Email"), email);
  await typeInto(page, page.getByLabel("Password"), password);
  await page.keyboard.press("Enter"); // submits the form
  await expect(page).toHaveURL(/\/onboarding$/);

  // The skip link is the first stop and jumps past the navigation.
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();

  await onStep("Channel");
  await typeInto(page, page.getByLabel("Channel name"), ONBOARDING.channel);
  await page.keyboard.press("Enter"); // Enter in a field submits the step
  await onStep("Audience");
  // Focus moves to the new step's heading, announcing it to screen readers.
  await expect(page.getByRole("heading", { level: 2, name: "Audience" })).toBeFocused();

  await typeInto(page, page.getByLabel("Niche"), ONBOARDING.niche);
  await typeInto(page, page.getByLabel("Audience"), ONBOARDING.audience);
  await typeInto(page, page.getByLabel("Tone"), ONBOARDING.tone);
  await save();

  await onStep("Look and voice");
  // Radio group: Tab reaches the selected option and arrows move the selection.
  const cinematic = page.getByRole("radio", { name: /Cinematic/ });
  const documentary = page.getByRole("radio", { name: /Documentary/ });
  await tabTo(page, cinematic);
  await arrowTo(page, "ArrowRight", documentary);
  await expect(documentary).toBeChecked();
  await arrowTo(page, "ArrowLeft", cinematic);
  await expect(cinematic).toBeChecked();
  await typeInto(page, page.getByLabel("Accent colour"), ONBOARDING.accent);
  await typeInto(page, page.getByLabel("Voice style"), ONBOARDING.voiceStyle);
  await save();

  await onStep("Schedule");
  await typeInto(page, page.getByLabel("Video length (seconds)"), ONBOARDING.seconds);
  await typeInto(page, page.getByLabel("Videos per day"), ONBOARDING.perDay);
  await tabTo(page, page.getByLabel("Time zone"));
  await expect(page.getByLabel("Time zone")).toHaveValue("Europe/London"); // the browser's zone
  await save();

  await onStep("Guardrails");
  for (const topic of ONBOARDING.topics) {
    await typeInto(page, page.getByLabel("Add a topic to avoid"), topic);
    await page.keyboard.press("Enter"); // adds the topic, does not submit the step
  }
  await expect(
    page.getByRole("list", { name: "Prohibited topics" }).getByRole("listitem"),
  ).toHaveCount(2);
  await save();

  await onStep("Budget and approvals");
  await typeInto(page, page.getByLabel("Monthly budget (USD)"), ONBOARDING.monthly);
  await typeInto(page, page.getByLabel("Budget per video (USD)"), ONBOARDING.perVideo);
  await typeInto(
    page,
    page.getByLabel("Approve spending automatically up to (USD per video)"),
    ONBOARDING.autoApprove,
  );
  await save();

  await onStep("Connections");
  await expect(page.getByRole("button", { name: "Connect YouTube" })).toBeDisabled();
  await activate(page, page.getByRole("button", { name: "Finish setup" }));
  await expect(page).toHaveURL(/\/assistant$/);
  await expectProfileSaved(page.request);

  await typeInto(page, page.getByLabel("Your request"), PROMPT);
  await page.keyboard.press("Enter"); // Enter sends, Shift+Enter would add a line
  const preview = page.getByRole("region", { name: "Brief preview" });
  await expect(preview.getByText("$0.00")).toBeVisible();
  await activate(page, preview.getByRole("button", { name: "Create 2 videos" }));
  await expect(preview.getByText("Started 2 videos")).toBeVisible();
  await activate(page, preview.getByRole("link", { name: "Watch progress in the queue" }));
  await expect(page).toHaveURL(/\/queue$/);

  await expect(runCards(page)).toHaveCount(2);
  const first = runCards(page).filter({ hasText: "video 1 of its brief" });
  const second = runCards(page).filter({ hasText: "video 2 of its brief" });
  await activate(page, second.getByRole("button", { name: /^Cancel run/ }));
  const dialog = page.getByRole("alertdialog", { name: "Cancel this run?" });
  await expect(dialog).toBeVisible();
  // Focus starts on the safe choice; Tab moves to the destructive one.
  await expect(dialog.getByRole("button", { name: "Keep running" })).toBeFocused();
  await activate(page, dialog.getByRole("button", { name: "Cancel run" }));
  await expect(dialog).toBeHidden();
  await expect(second).toHaveAttribute("data-status", "canceled");

  const seen = await waitForStatus(first, "awaiting_publish_approval", 8 * 60_000);
  test.info().annotations.push({ type: "statuses seen live", description: seen.join(" → ") });
  expect(seen.length).toBeGreaterThanOrEqual(3);
  await expect(first.getByText("Ready for review", { exact: true })).toBeVisible();
});
