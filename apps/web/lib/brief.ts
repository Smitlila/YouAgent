/**
 * The assistant's brief preview (spec §02): the parsed brief as an editable form, validated
 * with the API's limits (BriefCreate in apps/api/youagent_api/dto/runs.py) before it is sent.
 */
import type { Schemas } from "@youagent/contracts";
import { z } from "zod";

import { formatUsd, microToInput, parseUsd } from "@/lib/money";

export type BriefCreate = Schemas["BriefCreate"];
export type ParseOut = Schemas["ParseOut"];

const MAX_BRIEF_BUDGET_MICRO = 1_000_000_000; // the API's bound ($1,000)

export interface BriefForm {
  prompt: string;
  niche: string;
  language: string;
  count: string;
  targetSeconds: string;
  style: string;
  budgetCap: string;
  /** A `datetime-local` value in the owner's time zone, or empty. */
  deadline: string;
}

/**
 * Where a value came from when the request did not say (`defaults_used` from the parser):
 * the channel setup, or simply not set.
 */
export function defaultSource(field: string, defaultsUsed: readonly string[]): string | null {
  if (!defaultsUsed.includes(field)) return null;
  switch (field) {
    case "niche":
    case "style":
    case "language":
    case "target_seconds":
      return "from channel setup";
    case "count":
      return "default";
    case "budget_limit":
      return "no extra cap";
    case "deadline":
      return "none";
    default:
      return "default";
  }
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** ISO timestamp → `YYYY-MM-DDTHH:mm` in the browser's local time (for datetime-local). */
export function isoToLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function briefToForm(brief: BriefCreate): BriefForm {
  return {
    prompt: brief.prompt,
    niche: brief.niche ?? "",
    language: brief.language ?? "en",
    count: String(brief.count ?? 1),
    targetSeconds: String(brief.target_seconds ?? 45),
    style: brief.style ?? "",
    budgetCap: microToInput(brief.budget_limit_micro_usd ?? null),
    deadline: isoToLocalInput(brief.deadline ?? null),
  };
}

const schema = z.object({
  prompt: z
    .string()
    .trim()
    .min(3, "Describe the video in at least 3 characters.")
    .max(2000, "At most 2000 characters."),
  niche: z.string().trim().max(200, "At most 200 characters."),
  language: z.string().regex(/^[a-z]{2}(-[A-Z]{2})?$/, "Choose a language."),
  count: z
    .string()
    .regex(/^\d{1,2}$/, "Enter a whole number.")
    .transform(Number)
    .refine((n) => n >= 1 && n <= 10, "Between 1 and 10 videos."),
  targetSeconds: z
    .string()
    .regex(/^\d{1,3}$/, "Enter a whole number of seconds.")
    .transform(Number)
    .refine((n) => n >= 15 && n <= 180, "Between 15 and 180 seconds."),
  style: z.string().trim().max(200, "At most 200 characters."),
  budgetCap: z.string().transform((value, ctx) => {
    if (value.trim() === "") return null;
    const parsed = parseUsd(value, MAX_BRIEF_BUDGET_MICRO);
    if (!parsed.ok) {
      ctx.addIssue({ code: "custom", message: parsed.error });
      return z.NEVER;
    }
    return parsed.micro;
  }),
  deadline: z.string().transform((value, ctx) => {
    if (value.trim() === "") return null;
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      ctx.addIssue({ code: "custom", message: "Enter a valid date and time." });
      return z.NEVER;
    }
    return date.toISOString();
  }),
});

export type BriefFormErrors = Partial<Record<keyof BriefForm, string>>;

export function formToBrief(
  form: BriefForm,
  base: BriefCreate,
  now: Date = new Date(),
): { ok: true; brief: BriefCreate } | { ok: false; errors: BriefFormErrors } {
  const parsed = schema.safeParse(form);
  if (!parsed.success) {
    const errors: BriefFormErrors = {};
    for (const issue of parsed.error.issues) {
      const key = issue.path[0];
      if (typeof key === "string" && !(key in errors))
        errors[key as keyof BriefForm] = issue.message;
    }
    return { ok: false, errors };
  }
  const v = parsed.data;
  if (v.deadline !== null && new Date(v.deadline) <= now) {
    return { ok: false, errors: { deadline: "The deadline must be in the future." } };
  }
  return {
    ok: true,
    brief: {
      ...base,
      prompt: v.prompt,
      niche: v.niche || null,
      language: v.language,
      count: v.count,
      target_seconds: v.targetSeconds,
      style: v.style || null,
      budget_limit_micro_usd: v.budgetCap,
      deadline: v.deadline,
    },
  };
}

export type CostView =
  | { kind: "free"; label: string; detail: string }
  | { kind: "quoted_later"; label: string; detail: string };

/**
 * What to show for the estimate: `0` means every active provider is free; `null` means a paid
 * provider is active and the exact quote is made after storyboarding, before any paid call
 * (D-046). Spending above the auto-approve limit always waits for the owner.
 */
export function costView(
  estimate: number | null | undefined,
  autoApproveMicro: number | null | undefined,
): CostView {
  if (estimate === 0) {
    return {
      kind: "free",
      label: formatUsd(0),
      detail: "Every active provider is free (mock or local), so nothing will be charged.",
    };
  }
  const limit = autoApproveMicro ?? 0;
  return {
    kind: "quoted_later",
    label: "Quoted after storyboarding",
    detail:
      limit > 0
        ? `A paid provider is active. The exact cost is calculated before any paid call; anything above ${formatUsd(limit)} per video waits for your approval.`
        : "A paid provider is active. The exact cost is calculated before any paid call, and every paid step waits for your approval.",
  };
}
