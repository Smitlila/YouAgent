"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Check, Info, ShieldCheck } from "lucide-react";
import { useRouter } from "next/navigation";
import { RadioGroup } from "radix-ui";
import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { PageHeader } from "@/components/app-shell";
import { ProvidersPanel, YouTubePanel } from "@/components/connections";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select, Textarea } from "@/components/ui/field";
import { ErrorState, LoadingState, Notice } from "@/components/ui/states";
import { useToast } from "@/components/ui/toast";
import { type Channel, fetchProfile, keys, useChannels, useProfile } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import { cn } from "@/lib/cn";
import { ApiError } from "@/lib/errors";
import { newIdempotencyKey } from "@/lib/idempotency";
import {
  type FieldErrors,
  LANGUAGES,
  type Profile,
  STEPS,
  type SetupForm,
  type StepKey,
  VISUAL_STYLES,
  VOICES,
  browserTimeZone,
  missingSetup,
  profileToForm,
  stepPatch,
  validateStep,
} from "@/lib/onboarding";

import { TopicList } from "./topic-list";

export function OnboardingView() {
  const channels = useChannels();
  const channel = channels.data?.[0];
  const profile = useProfile(channel?.id);

  if (channels.isPending || (channel && profile.isPending)) {
    return <LoadingState label="Loading your channel setup" rows={4} />;
  }
  if (channels.isError)
    return <ErrorState error={channels.error} onRetry={() => void channels.refetch()} />;
  if (profile.isError)
    return <ErrorState error={profile.error} onRetry={() => void profile.refetch()} />;
  return <Wizard channel={channel} profile={profile.data ?? null} />;
}

function firstStep(channel: Channel | undefined, profile: Profile | null): number {
  if (!channel) return 0;
  const missing = missingSetup(profile);
  if (missing.includes("niche")) return 1;
  if (missing.includes("visual style")) return 2;
  return 0;
}

function Wizard({ channel, profile }: { channel: Channel | undefined; profile: Profile | null }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const toast = useToast();
  const isNew = !channel;
  const [stepIndex, setStepIndex] = useState(() => firstStep(channel, profile));
  const [form, setForm] = useState<SetupForm>(() =>
    profileToForm(profile, channel?.name ?? "", browserTimeZone()),
  );
  const [errors, setErrors] = useState<FieldErrors>({});
  const [saveError, setSaveError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const firstRender = useRef(true);
  // One key per wizard visit: a double submit creates one channel, not two.
  const channelKey = useMemo(() => newIdempotencyKey("onboarding-channel"), []);
  const profileKey = useMemo(() => newIdempotencyKey("onboarding-profile"), []);

  const step = STEPS[stepIndex] ?? STEPS[0];
  const isLast = stepIndex === STEPS.length - 1;

  // Move focus to the new step's heading so keyboard and screen-reader users land on it.
  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    headingRef.current?.focus();
  }, [stepIndex]);

  function update<K extends keyof SetupForm>(key: K, value: SetupForm[K]) {
    setForm((current) => ({ ...current, [key]: value }));
    setErrors((current) => ({ ...current, [key]: undefined }));
  }

  function goTo(index: number) {
    setErrors({});
    setSaveError(null);
    setStepIndex(index);
  }

  async function ensureProfile(channelId: string): Promise<Profile> {
    const cached = queryClient.getQueryData<Profile | null>(keys.profile(channelId));
    if (cached) return cached;
    const fetched = await fetchProfile(channelId);
    if (fetched) return fetched;
    return api.createProfile({ channel_id: channelId }, profileKey);
  }

  async function saveStep(key: StepKey): Promise<boolean> {
    if (key === "connections") return true;
    const result = validateStep(key, form);
    if (!result.ok) {
      setErrors(result.errors);
      return false;
    }
    if (key === "channel") {
      const name = form.channelName.trim();
      if (!channel) {
        const created = await api.createChannel({ name }, channelKey);
        // Cache the new channel's profile BEFORE the channel list changes: otherwise the page
        // would show its loading state for a moment and unmount this wizard (losing its state).
        await queryClient.fetchQuery({
          queryKey: keys.profile(created.id),
          queryFn: () => fetchProfile(created.id),
        });
        queryClient.setQueryData<Channel[]>(keys.channels, [created]);
        await queryClient.invalidateQueries({ queryKey: keys.channels });
      } else if (channel.name !== name) {
        const updated = await api.patchChannel(channel.id, { name });
        queryClient.setQueryData<Channel[]>(keys.channels, (list) =>
          (list ?? []).map((c) => (c.id === updated.id ? updated : c)),
        );
      }
      return true;
    }
    const channelId = channel?.id ?? queryClient.getQueryData<Channel[]>(keys.channels)?.[0]?.id;
    if (!channelId) throw new Error("The channel has not been created yet.");
    const current = await ensureProfile(channelId);
    const patch = stepPatch(key, form, current);
    if (Object.keys(patch).length === 0) return true; // nothing changed: no new revision
    const saved = await api.patchProfile(current.id, current.revision, patch);
    queryClient.setQueryData(keys.profile(channelId), saved);
    return true;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setSaveError(null);
    try {
      const ok = await saveStep(step.key);
      if (!ok) return;
      if (isLast) {
        toast.show({
          tone: "success",
          title: "Channel setup saved",
          description: "Describe your first video to the assistant.",
        });
        router.push("/assistant");
        return;
      }
      goTo(stepIndex + 1);
    } catch (error) {
      if (error instanceof ApiError && error.code === "stale_revision" && channel) {
        // Someone else saved first: load their version; the owner's edits stay in the form.
        await queryClient.invalidateQueries({ queryKey: keys.profile(channel.id) });
      }
      setSaveError(error);
    } finally {
      setSaving(false);
    }
  }

  const stepContent: Record<StepKey, ReactNode> = {
    channel: <ChannelStep form={form} errors={errors} update={update} isNew={isNew} />,
    audience: <AudienceStep form={form} errors={errors} update={update} />,
    style: <StyleStep form={form} errors={errors} update={update} />,
    schedule: <ScheduleStep form={form} errors={errors} update={update} />,
    guardrails: (
      <TopicList
        topics={form.prohibitedTopics}
        onChange={(t) => update("prohibitedTopics", t)}
        error={errors.prohibitedTopics}
      />
    ),
    budget: <BudgetStep form={form} errors={errors} update={update} />,
    connections: (
      <div className="space-y-6">
        <ProvidersPanel headingLevel="h3" />
        <YouTubePanel
          channel={channel ?? queryClient.getQueryData<Channel[]>(keys.channels)?.[0]}
          headingLevel="h3"
        />
      </div>
    ),
  };

  return (
    <>
      <PageHeader
        title={isNew ? "Set up your channel" : "Channel setup"}
        description="Tell YouAgent what to make and how. Each step is saved when you continue, and you can change anything later."
      />
      {/* minmax(0, 1fr): on a phone the step list scrolls inside its own box instead of
          widening the page. */}
      <div className="grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-[14rem_minmax(0,1fr)]">
        <nav aria-label="Setup steps" className="min-w-0">
          <ol className="flex gap-2 overflow-x-auto pb-1 lg:flex-col lg:overflow-visible">
            {STEPS.map((s, index) => {
              const current = index === stepIndex;
              const reachable = !isNew || index === 0;
              const done = index < stepIndex;
              return (
                <li key={s.key} className="shrink-0">
                  <button
                    type="button"
                    onClick={() => goTo(index)}
                    disabled={!reachable || saving}
                    aria-current={current ? "step" : undefined}
                    className={cn(
                      "flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm transition-colors disabled:cursor-not-allowed",
                      current
                        ? "bg-accent-soft font-medium text-accent-soft-fg"
                        : "text-muted hover:bg-surface-2 hover:text-fg disabled:hover:bg-transparent",
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className={cn(
                        "flex size-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold",
                        current
                          ? "border-transparent bg-accent text-accent-fg"
                          : done
                            ? "border-transparent bg-success-bg text-success-fg"
                            : "border-border-strong",
                      )}
                    >
                      {done ? <Check className="size-3.5" /> : index + 1}
                    </span>
                    <span className="whitespace-nowrap">{s.title}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>

        <Card className="p-5 sm:p-6">
          <form onSubmit={onSubmit} noValidate className="space-y-6">
            <div className="space-y-1">
              <p className="text-xs font-medium tracking-wide text-muted uppercase">
                Step {stepIndex + 1} of {STEPS.length}
              </p>
              <h2
                ref={headingRef}
                tabIndex={-1}
                className="text-xl font-semibold text-fg outline-none"
              >
                {step.title}
              </h2>
              <p className="text-sm text-muted">{step.description}</p>
            </div>
            {saveError ? <ErrorState error={saveError} compact /> : null}
            {stepContent[step.key]}
            <div className="flex flex-col-reverse gap-2 border-t border-border pt-5 sm:flex-row sm:justify-between">
              <Button
                variant="secondary"
                onClick={() => goTo(stepIndex - 1)}
                disabled={stepIndex === 0 || saving}
              >
                Back
              </Button>
              <Button type="submit" loading={saving}>
                {isLast ? "Finish setup" : "Save and continue"}
              </Button>
            </div>
          </form>
        </Card>
      </div>
    </>
  );
}

interface StepProps {
  form: SetupForm;
  errors: FieldErrors;
  update: <K extends keyof SetupForm>(key: K, value: SetupForm[K]) => void;
}

function ChannelStep({ form, errors, update, isNew }: StepProps & { isNew: boolean }) {
  return (
    <div className="space-y-5">
      <Field
        label="Channel name"
        description="Used inside YouAgent only; it does not have to match your YouTube channel."
        error={errors.channelName}
      >
        <Input
          value={form.channelName}
          onChange={(e) => update("channelName", e.target.value)}
          maxLength={120}
        />
      </Field>
      {isNew ? (
        <Notice icon={Info}>
          YouAgent starts in mock mode: it makes labelled test videos with free mock providers,
          spends nothing and publishes nothing.
        </Notice>
      ) : null}
    </div>
  );
}

function AudienceStep({ form, errors, update }: StepProps) {
  const languages = LANGUAGES.some((l) => l.code === form.language)
    ? LANGUAGES
    : [...LANGUAGES, { code: form.language, label: form.language }];
  return (
    <div className="space-y-5">
      <Field
        label="Niche"
        description="What the channel is about. YouAgent never picks one for you."
        error={errors.niche}
      >
        <Input
          value={form.niche}
          onChange={(e) => update("niche", e.target.value)}
          placeholder="For example: surprising science facts"
          maxLength={200}
          list="niche-ideas"
        />
      </Field>
      <datalist id="niche-ideas">
        <option value="Surprising science facts" />
        <option value="History in 60 seconds" />
        <option value="Personal finance basics" />
        <option value="Tech explained simply" />
        <option value="Nature and animals" />
      </datalist>
      <Field
        label="Audience"
        hint="optional"
        description="Who you are making videos for."
        error={errors.audience}
      >
        <Textarea
          value={form.audience}
          onChange={(e) => update("audience", e.target.value)}
          placeholder="For example: curious teenagers and adults who like quick, accurate explanations"
          maxLength={1000}
          rows={3}
        />
      </Field>
      <div className="grid gap-5 sm:grid-cols-2">
        <Field label="Language" error={errors.language}>
          <Select value={form.language} onChange={(e) => update("language", e.target.value)}>
            {languages.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Tone" hint="optional" error={errors.tone}>
          <Input
            value={form.tone}
            onChange={(e) => update("tone", e.target.value)}
            placeholder="Curious, upbeat, no hype"
            maxLength={200}
          />
        </Field>
      </div>
    </div>
  );
}

function StyleStep({ form, errors, update }: StepProps) {
  const preset = VISUAL_STYLES.find((s) => s.value === form.visualStyle);
  const [custom, setCustom] = useState(form.visualStyle !== "" && !preset);
  const customInput = useRef<HTMLInputElement>(null);
  const focusCustom = useRef(false);
  // After the owner picks "Custom", move focus to the text box that just appeared.
  useEffect(() => {
    if (custom && focusCustom.current) {
      focusCustom.current = false;
      customInput.current?.focus();
    }
  }, [custom]);
  const choice = custom ? "custom" : (preset?.value ?? "");
  const swatch = /^#[0-9a-fA-F]{6}$/.test(form.accentColor) ? form.accentColor : null;
  return (
    <div className="space-y-6">
      <fieldset className="space-y-3">
        <legend className="text-sm font-medium text-fg">Visual style</legend>
        <p id="style-help" className="text-sm text-muted">
          Sets the look of every scene. Use the arrow keys to move between options.
        </p>
        <RadioGroup.Root
          value={choice}
          onValueChange={(value) => {
            if (value === "custom") {
              focusCustom.current = true;
              setCustom(true);
              update("visualStyle", preset ? "" : form.visualStyle);
            } else {
              setCustom(false);
              update("visualStyle", value);
            }
          }}
          aria-describedby={errors.visualStyle ? "style-help style-error" : "style-help"}
          className="grid gap-2 sm:grid-cols-2"
        >
          {[
            ...VISUAL_STYLES,
            { value: "custom", label: "Custom", hint: "Describe your own style" },
          ].map((option) => (
            <RadioGroup.Item
              key={option.value}
              value={option.value}
              className="group flex items-start gap-3 rounded-lg border border-border-strong bg-surface p-3 text-left hover:bg-surface-2 data-[state=checked]:border-accent data-[state=checked]:bg-accent-soft"
            >
              <span
                aria-hidden="true"
                className="mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border border-border-strong group-data-[state=checked]:border-accent"
              >
                <RadioGroup.Indicator className="size-2 rounded-full bg-accent" />
              </span>
              <span>
                <span className="block text-sm font-medium text-fg">{option.label}</span>
                <span className="block text-sm text-muted">{option.hint}</span>
              </span>
            </RadioGroup.Item>
          ))}
        </RadioGroup.Root>
        {errors.visualStyle && !custom ? (
          <p id="style-error" className="text-sm font-medium text-danger-fg">
            {errors.visualStyle}
          </p>
        ) : null}
      </fieldset>
      {custom ? (
        <Field label="Describe your style" error={errors.visualStyle}>
          <Input
            value={form.visualStyle}
            onChange={(e) => update("visualStyle", e.target.value)}
            placeholder="For example: hand-drawn chalkboard look"
            maxLength={100}
            ref={customInput}
          />
        </Field>
      ) : null}
      <Field
        label="Accent colour"
        hint="optional"
        description="A hex colour like #7C5CFF. Used for titles and highlights once branded templates arrive (M5)."
        error={errors.accentColor}
      >
        <div className="flex items-center gap-3">
          <Input
            value={form.accentColor}
            onChange={(e) => update("accentColor", e.target.value)}
            placeholder="#7C5CFF"
            maxLength={7}
            className="max-w-40 font-mono"
          />
          <span
            aria-hidden="true"
            className="size-8 shrink-0 rounded-md border border-border-strong"
            style={swatch ? { backgroundColor: swatch } : undefined}
          />
        </div>
      </Field>
      <div className="grid gap-5 sm:grid-cols-2">
        <Field
          label="Narration voice"
          description="More voices arrive with real narration providers (M4)."
          error={errors.voice}
        >
          <Select value={form.voice} onChange={(e) => update("voice", e.target.value)}>
            {VOICES.map((v) => (
              <option key={v.value} value={v.value}>
                {v.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Voice style"
          hint="optional"
          description="How the narration should sound."
          error={errors.voiceStyle}
        >
          <Input
            value={form.voiceStyle}
            onChange={(e) => update("voiceStyle", e.target.value)}
            placeholder="Warm and energetic"
            maxLength={200}
          />
        </Field>
      </div>
    </div>
  );
}

function ScheduleStep({ form, errors, update }: StepProps) {
  const zones = useMemo(() => {
    let list: string[];
    try {
      list = Intl.supportedValuesOf("timeZone");
    } catch {
      list = [];
    }
    if (!list.includes("UTC")) list = ["UTC", ...list];
    return list.includes(form.timezone) ? list : [form.timezone, ...list];
  }, [form.timezone]);
  return (
    <div className="space-y-5">
      <div className="grid gap-5 sm:grid-cols-2">
        <Field
          label="Video length (seconds)"
          description="15 to 180. Shorts work best at 30 to 60."
          error={errors.targetSeconds}
        >
          <Input
            type="number"
            inputMode="numeric"
            min={15}
            max={180}
            value={form.targetSeconds}
            onChange={(e) => update("targetSeconds", e.target.value)}
          />
        </Field>
        <Field
          label="Videos per day"
          description="0 to 10. 0 means only when you ask."
          error={errors.frequencyPerDay}
        >
          <Input
            type="number"
            inputMode="numeric"
            min={0}
            max={10}
            value={form.frequencyPerDay}
            onChange={(e) => update("frequencyPerDay", e.target.value)}
          />
        </Field>
      </div>
      <Field
        label="Time zone"
        description="Used for deadlines and, later, publishing schedules."
        error={errors.timezone}
      >
        <Select value={form.timezone} onChange={(e) => update("timezone", e.target.value)}>
          {zones.map((zone) => (
            <option key={zone} value={zone}>
              {zone.replaceAll("_", " ")}
            </option>
          ))}
        </Select>
      </Field>
      <Notice icon={Info}>
        Nothing is made automatically yet: you start each video from the assistant. An automatic
        planner (off by default) arrives with publishing in M6.
      </Notice>
    </div>
  );
}

function MoneyInput({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <div className="relative">
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-sm text-muted"
      >
        $
      </span>
      <Input
        inputMode="decimal"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="pl-7"
      />
    </div>
  );
}

function BudgetStep({ form, errors, update }: StepProps) {
  return (
    <div className="space-y-5">
      <div className="grid gap-5 sm:grid-cols-2">
        <Field
          label="Monthly budget (USD)"
          description="The most YouAgent may spend in a month."
          error={errors.monthlyBudget}
        >
          <MoneyInput value={form.monthlyBudget} onChange={(v) => update("monthlyBudget", v)} />
        </Field>
        <Field
          label="Budget per video (USD)"
          description="The most a single video may cost."
          error={errors.perRunBudget}
        >
          <MoneyInput value={form.perRunBudget} onChange={(v) => update("perRunBudget", v)} />
        </Field>
      </div>
      <Field
        label="Approve spending automatically up to (USD per video)"
        description="A video whose estimated cost is above this waits for your approval. $0 means you approve every paid step."
        error={errors.spendAutoApprove}
      >
        <MoneyInput value={form.spendAutoApprove} onChange={(v) => update("spendAutoApprove", v)} />
      </Field>
      <div className="flex items-start gap-3 rounded-lg border border-border p-4 text-sm">
        <ShieldCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-success-fg" />
        <div>
          <p className="font-medium text-fg">Publishing approval: always required</p>
          <p className="text-muted">
            Every video waits for your review before anything is uploaded, and uploads start
            private.
          </p>
        </div>
      </div>
      <Notice icon={Info}>
        Mock and local providers are free. Paid providers stay off until you enable live mode, so
        nothing is charged now.
      </Notice>
    </div>
  );
}
