import { type Locator, type Page, expect } from "@playwright/test";

/**
 * Moves focus with Tab (or Shift+Tab) until `target` has it. Locators are only used to CHECK
 * where focus is, never to click: the keyboard-only spec drives the UI with key presses alone.
 */
export async function tabTo(
  page: Page,
  target: Locator,
  { max = 80, backwards = false }: { max?: number; backwards?: boolean } = {},
): Promise<void> {
  for (let i = 0; i <= max; i++) {
    const focused = await target.evaluate((el) => el === document.activeElement).catch(() => false);
    if (focused) return;
    await page.keyboard.press(backwards ? "Shift+Tab" : "Tab");
  }
  throw new Error(`Keyboard focus never reached ${target.toString()} within ${max} presses.`);
}

/** Focus a text field with Tab, clear it, and type. */
export async function typeInto(page: Page, field: Locator, text: string): Promise<void> {
  await tabTo(page, field);
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.press("Backspace");
  if (text) await page.keyboard.type(text);
}

/** Focus a control with Tab and activate it with Enter. */
export async function activate(page: Page, control: Locator, key: "Enter" | "Space" = "Enter") {
  await tabTo(page, control);
  await page.keyboard.press(key === "Space" ? " " : "Enter");
}

/**
 * Presses an arrow key the way a person does: held down until focus has moved to `next`, then
 * released. Radix radio groups move focus on the next tick and select the newly focused option
 * only while the arrow key is still down, so a zero-length synthetic press would move focus
 * without selecting.
 */
export async function arrowTo(
  page: Page,
  key: "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight",
  next: Locator,
): Promise<void> {
  await page.keyboard.down(key);
  try {
    await expect(next).toBeFocused();
  } finally {
    await page.keyboard.up(key);
  }
}
