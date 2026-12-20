/**
 * The onboarding wizard's model (spec §02): every field the owner chooses, how it is
 * validated (mirroring the API's limits in apps/api/youagent_api/dto/channels.py), and how it
 * maps onto the channel profile. Each step saves only what changed, as one profile revision.
 */
import type { Schemas } from "@youagent/contracts";
import { z } from "zod";

import { MICRO_PER_USD, microToInput, parseUsd } from "@/lib/money";

export type Profile = Schemas["ProfileOut"];
export type ProfilePatch = Schemas["ProfilePatch"];

export const STEPS = [
  { key: "channel", title: "Channel", description: "Name the channel this studio works for." },
  {
    key: "audience",
    title: "Audience",
    description: "What the channel is about and who it is for.",
  },
  { key: "style", title: "Look and voice", description: "Visual identity and narration voice." },
  {
    key: "schedule",
    title: "Schedule",
    description: "Video length, how often, and your time zone.",
  },
  { key: "guardrails", title: "Guardrails", description: "Topics YouAgent must never cover." },
  {
    key: "budget",
    title: "Budget and approvals",
    description: "Spending limits and what needs your approval.",
  },
  {
    key: "connections",
    title: "Connections",
    description: "AI providers and YouTube, connected separately.",
  },
] as const;

export type StepKey = (typeof STEPS)[number]["key"];

export const LANGUAGES = [
  { code: "en", label: "English" },
  { code: "en-GB", label: "English (UK)" },
  { code: "es", label: "Spanish" },
  { code: "fr", label: "French" },
  { code: "de", label: "German" },
  { code: "it", label: "Italian" },
  { code: "pt-BR", label: "Portuguese (Brazil)" },
  { code: "nl", label: "Dutch" },
  { code: "hi", label: "Hindi" },
  { code: "ja", label: "Japanese" },
  { code: "ko", label: "Korean" },
  { code: "zh", label: "Chinese" },
] as const;

export const VISUAL_STYLES = [
  { value: "cinematic", label: "Cinematic", hint: "Dramatic light, depth, slow camera moves" },
  { value: "documentary", label: "Documentary", hint: "Natural, factual, archival feel" },
  { value: "minimal", label: "Minimal", hint: "Clean shapes, lots of space, calm motion" },
  { value: "playful", label: "Playful", hint: "Bright colours, bouncy motion" },
  { value: "bold", label: "Bold", hint: "High contrast, big type, punchy cuts" },
] as const;

/** Narration voices. Real voice choices arrive with the narration providers in M4. */
export const VOICES = [{ value: "default", label: "Default narrator" }] as const;

export interface SetupForm {
  channelName: string;
  niche: string;
  audience: string;
  language: string;
  tone: string;
  visualStyle: string;
  accentColor: string;
  voice: string;
  voiceStyle: string;
  targetSeconds: string;
  frequencyPerDay: string;
  timezone: string;
  prohibitedTopics: string[];
  monthlyBudget: string;
  perRunBudget: string;
  spendAutoApprove: string;
}

const MAX_BUDGET_MICRO = 10_000_000_000; // the API's sanity bound ($10,000)
const MAX_AUTO_APPROVE_MICRO = 1_000_000_000; // ApprovalPolicy bound ($1,000)

const optionalText = (max: number) => z.string().trim().max(max, `At most ${max} characters.`);

export const topicSchema = z
  .string()
  .trim()
  .min(1, "A topic cannot be empty.")
  .max(100, "At most 100 characters per topic.");

function usd(max: number) {
  return z.string().transform((value, ctx) => {
    const parsed = parseUsd(value, max);
    if (!parsed.ok) {
      ctx.addIssue({ code: "custom", message: parsed.error });
      return z.NEVER;
    }
    return parsed.micro;
  });
}

const intIn = (min: number, max: number, what: string) =>
  z
    .string()
    .trim()
    .regex(/^\d{1,4}$/, `Enter a whole number of ${what}.`)
    .transform(Number)
    .refine((n) => n >= min && n <= max, `Choose between ${min} and ${max} ${what}.`);

export const stepSchemas = {
  channel: z.object({
    channelName: z
      .string()
      .trim()
      .min(1, "Give the channel a name.")
      .max(120, "At most 120 characters."),
  }),
  audience: z.object({
    niche: z
      .string()
      .trim()
      .min(1, "Choose a niche: YouAgent never assumes one.")
      .max(200, "At most 200 characters."),
    audience: optionalText(1000),
    language: z.string().regex(/^[a-z]{2}(-[A-Z]{2})?$/, "Choose a language."),
    tone: optionalText(200),
  }),
  style: z.object({
    visualStyle: z
      .string()
      .trim()
      .min(1, "Choose or describe a visual style.")
      .max(100, "At most 100 characters."),
    accentColor: z
      .string()
      .trim()
      .regex(/^(#[0-9a-fA-F]{6})?$/, "Use a colour like #7C5CFF, or leave it empty."),
    voice: z.string().min(1, "Choose a voice.").max(100),
    voiceStyle: optionalText(200),
  }),
  schedule: z.object({
    targetSeconds: intIn(15, 180, "seconds"),
    frequencyPerDay: intIn(0, 10, "videos a day"),
    timezone: z.string().min(1, "Choose your time zone.").max(64),
  }),
  guardrails: z.object({
    prohibitedTopics: z.array(topicSchema).max(50, "At most 50 topics."),
  }),
  budget: z
    .object({
      monthlyBudget: usd(MAX_BUDGET_MICRO),
      perRunBudget: usd(MAX_BUDGET_MICRO),
      spendAutoApprove: usd(MAX_AUTO_APPROVE_MICRO),
    })
    .superRefine((value, ctx) => {
      if (value.perRunBudget > value.monthlyBudget) {
        ctx.addIssue({
          code: "custom",
          path: ["perRunBudget"],
          message: "A single video cannot be allowed more than the monthly budget.",
        });
      }
      if (value.spendAutoApprove > value.perRunBudget) {
        ctx.addIssue({
          code: "custom",
          path: ["spendAutoApprove"],
          message: "The auto-approve limit cannot be above the per-video budget.",
        });
      }
    }),
} as const;

export type ValidatedStep = Exclude<StepKey, "connections">;
export type FieldErrors = Partial<Record<keyof SetupForm, string>>;

export type StepResult<K extends ValidatedStep> =
  { ok: true; value: z.output<(typeof stepSchemas)[K]> } | { ok: false; errors: FieldErrors };

export function validateStep<K extends ValidatedStep>(step: K, form: SetupForm): StepResult<K> {
  const parsed = stepSchemas[step].safeParse(form);
  if (parsed.success) return { ok: true, value: parsed.data as z.output<(typeof stepSchemas)[K]> };
  const errors: FieldErrors = {};
  for (const issue of parsed.error.issues) {
    const key = issue.path[0];
    if (typeof key === "string" && !(key in errors)) {
      const suffix =
        issue.path.length > 1 && typeof issue.path[1] === "number"
          ? ` (topic ${issue.path[1] + 1})`
          : "";
      errors[key as keyof SetupForm] = `${issue.message}${suffix}`;
    }
  }
  return { ok: false, errors };
}

function str(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** The form for an existing profile (or the defaults for a brand-new channel). */
export function profileToForm(
  profile: Profile | null,
  channelName: string,
  fallbackTimeZone = "UTC",
): SetupForm {
  const visual = profile?.visual_identity ?? {};
  const voice = profile?.voice ?? {};
  const policy = profile?.approval_policy ?? {};
  const autoApprove =
    typeof policy.spend_auto_approve_micro_usd === "number"
      ? policy.spend_auto_approve_micro_usd
      : 0;
  // A new profile's time zone is the API default (UTC): suggest the browser's instead.
  const timezone = profile && profile.revision > 1 ? profile.timezone : fallbackTimeZone;
  return {
    channelName,
    niche: profile?.niche ?? "",
    audience: profile?.audience ?? "",
    language: profile?.language ?? "en",
    tone: profile?.tone ?? "",
    visualStyle: str(visual.style),
    accentColor: str(visual.accent_color),
    voice: str(voice.voice, "default") || "default",
    voiceStyle: str(voice.style),
    targetSeconds: String(profile?.target_seconds ?? 45),
    frequencyPerDay: String(profile?.frequency_per_day ?? 2),
    timezone,
    prohibitedTopics: [...(profile?.prohibited_topics ?? [])],
    monthlyBudget: microToInput(profile?.monthly_budget_micro_usd ?? 150 * MICRO_PER_USD),
    perRunBudget: microToInput(profile?.per_run_budget_micro_usd ?? 5 * MICRO_PER_USD),
    spendAutoApprove: microToInput(autoApprove),
  };
}

const orNull = (value: string) => (value.trim() === "" ? null : value.trim());

/** Drops keys whose value equals the profile's, so an unchanged step saves nothing. */
function changed(patch: ProfilePatch, profile: Profile): ProfilePatch {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(patch)) {
    const current = (profile as unknown as Record<string, unknown>)[key];
    if (JSON.stringify(current ?? null) !== JSON.stringify(value ?? null)) out[key] = value;
  }
  return out as ProfilePatch;
}

/** The profile changes one validated step makes; empty when nothing changed. */
export function stepPatch(
  step: Exclude<ValidatedStep, "channel">,
  form: SetupForm,
  profile: Profile,
): ProfilePatch {
  switch (step) {
    case "audience":
      return changed(
        {
          niche: form.niche.trim(),
          audience: orNull(form.audience),
          language: form.language,
          tone: orNull(form.tone),
        },
        profile,
      );
    case "style": {
      // The API replaces whole maps: keep any keys this form does not edit.
      const visual: Record<string, unknown> = {
        ...profile.visual_identity,
        style: form.visualStyle.trim(),
      };
      if (form.accentColor.trim()) visual.accent_color = form.accentColor.trim().toUpperCase();
      else delete visual.accent_color;
      const voice: Record<string, unknown> = { ...profile.voice, voice: form.voice };
      if (form.voiceStyle.trim()) voice.style = form.voiceStyle.trim();
      else delete voice.style;
      return changed({ visual_identity: visual, voice }, profile);
    }
    case "schedule": {
      const v = stepSchemas.schedule.parse(form);
      return changed(
        {
          target_seconds: v.targetSeconds,
          frequency_per_day: v.frequencyPerDay,
          timezone: v.timezone,
        },
        profile,
      );
    }
    case "guardrails": {
      const topics = dedupeTopics(form.prohibitedTopics);
      return changed({ prohibited_topics: topics }, profile);
    }
    case "budget": {
      const v = stepSchemas.budget.parse(form);
      return changed(
        {
          monthly_budget_micro_usd: v.monthlyBudget,
          per_run_budget_micro_usd: v.perRunBudget,
          approval_policy: {
            schema_version: 1,
            spend_auto_approve_micro_usd: v.spendAutoApprove,
            // Human review before publishing stays required (spec §01, §09).
            require_publish_approval: true,
          },
        },
        profile,
      );
    }
  }
}

/** Trimmed, case-insensitively unique topics in their original order. */
export function dedupeTopics(topics: readonly string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of topics) {
    const topic = raw.trim();
    const key = topic.toLowerCase();
    if (topic && !seen.has(key)) {
      seen.add(key);
      out.push(topic);
    }
  }
  return out;
}

/** What still needs choosing before the channel is set up (shown on the overview). */
export function missingSetup(profile: Profile | null): string[] {
  if (!profile) return ["channel profile"];
  const missing: string[] = [];
  if (!profile.niche) missing.push("niche");
  if (typeof profile.visual_identity.style !== "string" || !profile.visual_identity.style)
    missing.push("visual style");
  return missing;
}
