import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { type Browser, type Page, expect, test } from "@playwright/test";

import { PROMPT } from "./support/flow";
import { OUTPUT_DIR, credentials } from "./support/stack";

/**
 * Runs after the flows (01, 02), so the queue has runs in it. For both viewports the
 * acceptance criteria name (390×844 and 1440×900) and both themes: every page is scanned with
 * axe (WCAG 2.1 A/AA; serious or critical violations fail) and saved as a full-page
 * screenshot for review.
 */
const VIEWPORTS = [
  { name: "mobile", width: 390, height: 844 },
  { name: "desktop", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const SHOTS = path.join(OUTPUT_DIR, "screenshots");

interface Finding {
  page: string;
  viewport: string;
  theme: string;
  id: string;
  impact: string | null | undefined;
  help: string;
  nodes: number;
}
const findings: Finding[] = [];

async function scan(page: Page, name: string, viewport: string, theme: string): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  for (const v of results.violations) {
    findings.push({
      page: name,
      viewport,
      theme,
      id: v.id,
      impact: v.impact,
      help: v.help,
      nodes: v.nodes.length,
    });
  }
  const blocking = results.violations.filter(
    (v) => v.impact === "serious" || v.impact === "critical",
  );
  expect(
    blocking.map(
      (v) =>
        `${v.id} (${v.impact}): ${v.help} → ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`,
    ),
    `${name} @ ${viewport}/${theme}`,
  ).toEqual([]);
  // Nothing on the page may push it wider than the viewport (no sideways scrolling).
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, `horizontal overflow on ${name} @ ${viewport}/${theme}`).toBeLessThanOrEqual(0);
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({
    path: path.join(SHOTS, `${viewport}-${theme}-${name}.png`),
    fullPage: true,
  });
}

async function newPage(browser: Browser, viewport: (typeof VIEWPORTS)[number], theme: string) {
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    colorScheme: theme as "light" | "dark",
    locale: "en-US",
    timezoneId: "Europe/London",
    reducedMotion: "reduce", // stable screenshots
  });
  return { context, page: await context.newPage() };
}

async function signIn(page: Page): Promise<void> {
  const { email, password } = credentials();
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/$/);
}

for (const viewport of VIEWPORTS) {
  for (const theme of THEMES) {
    test(`axe and screenshots: ${viewport.name} ${viewport.width}×${viewport.height}, ${theme}`, async ({
      browser,
    }) => {
      const { context, page } = await newPage(browser, viewport, theme);
      const label = viewport.name;

      await page.goto("/login");
      await expect(page.getByRole("heading", { name: "Sign in to YouAgent" })).toBeVisible();
      await scan(page, "login", label, theme);
      await page.getByRole("button", { name: "Sign in" }).click(); // empty form: inline errors
      await expect(page.getByText("Enter your email.")).toBeVisible();
      await scan(page, "login-errors", label, theme);

      await signIn(page);
      await expect(page.getByRole("heading", { level: 2, name: "Production queue" })).toBeVisible();
      await expect(page.getByRole("term").first()).toBeVisible();
      await scan(page, "overview", label, theme);

      await page.goto("/queue");
      await expect(page.locator("[data-run-id]").first()).toBeVisible();
      await expect(page.locator("[data-run-id] h3").first()).not.toBeEmpty();
      await scan(page, "queue", label, theme);
      await page.locator("[data-run-id] summary").first().click();
      await expect(page.locator("[data-run-id] details[open] li").first()).toBeVisible();
      await scan(page, "queue-steps-open", label, theme);

      await page.goto("/assistant");
      await expect(page.getByLabel("Your request")).toBeVisible();
      await scan(page, "assistant-empty", label, theme);
      await page.getByLabel("Your request").fill(PROMPT);
      await page.getByRole("button", { name: "Preview brief" }).click();
      const preview = page.getByRole("region", { name: "Brief preview" });
      await expect(preview.getByText("Not started")).toBeVisible();
      await scan(page, "assistant-preview", label, theme);
      await preview.getByRole("button", { name: "Adjust details" }).click();
      await expect(preview.getByLabel("Number of videos")).toBeVisible();
      await scan(page, "assistant-adjust", label, theme);

      await page.goto("/connections");
      await expect(page.getByRole("heading", { name: "AI providers" })).toBeVisible();
      await expect(page.locator("[data-mock-badge]").first()).toBeVisible();
      await scan(page, "connections", label, theme);

      await page.goto("/onboarding");
      await expect(page.getByRole("heading", { level: 2, name: "Channel" })).toBeVisible();
      await scan(page, "setup-channel", label, theme);
      for (const step of ["Look and voice", "Budget and approvals", "Guardrails"]) {
        await page
          .getByRole("navigation", { name: "Setup steps" })
          .getByRole("button", { name: step })
          .click();
        await expect(page.getByRole("heading", { level: 2, name: step })).toBeVisible();
        await scan(page, `setup-${step.split(" ")[0]!.toLowerCase()}`, label, theme);
      }

      if (viewport.name === "mobile") {
        await page.getByRole("button", { name: "Open navigation" }).click();
        const drawer = page.getByRole("dialog", { name: "Navigation" });
        await expect(drawer.getByRole("link", { name: "Queue" })).toBeVisible();
        await scan(page, "mobile-navigation", label, theme);
        await page.keyboard.press("Escape");
        await expect(drawer).toBeHidden();
      }
      await context.close();
    });
  }
}

test.afterAll(() => {
  mkdirSync(OUTPUT_DIR, { recursive: true });
  writeFileSync(path.join(OUTPUT_DIR, "axe-findings.json"), JSON.stringify(findings, null, 2));
});
