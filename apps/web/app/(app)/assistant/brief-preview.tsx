"use client";

import type { Schemas } from "@youagent/contracts";
import { CheckCircle2, Info, ListVideo } from "lucide-react";
import Link from "next/link";
import { type FormEvent, useMemo, useState } from "react";

import { Badge, MockBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Input, Select } from "@/components/ui/field";
import { ErrorState, Notice } from "@/components/ui/states";
import { useToast } from "@/components/ui/toast";
import { api } from "@/lib/api/client";
import {
  type BriefCreate,
  type BriefForm,
  type BriefFormErrors,
  type ParseOut,
  briefToForm,
  costView,
  defaultSource,
  formToBrief,
} from "@/lib/brief";
import { newIdempotencyKey } from "@/lib/idempotency";
import { formatUsd } from "@/lib/money";
import { LANGUAGES } from "@/lib/onboarding";
import { shortId } from "@/lib/runs";

type State = "preview" | "editing" | "creating" | "created" | "discarded";

function languageLabel(code: string | null | undefined): string {
  return LANGUAGES.find((l) => l.code === code)?.label ?? code ?? "—";
}

function formatDeadline(iso: string | null | undefined): string {
  if (!iso) return "None";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** The parsed brief: what will be made, what was assumed, what it costs, and the confirm step. */
export function BriefPreview({ parse, onCreated }: { parse: ParseOut; onCreated: () => void }) {
  const toast = useToast();
  const [brief, setBrief] = useState<BriefCreate | null>(parse.brief);
  const [state, setState] = useState<State>("preview");
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState<Schemas["BriefCreated"] | null>(null);
  // One key per preview: a double click or a retried request creates the brief once.
  const key = useMemo(() => newIdempotencyKey("assistant-brief"), []);

  if (!brief) {
    return (
      <Notice tone="warning" icon={Info} title="Set up a channel first">
        <p>
          Briefs belong to a channel, and you do not have one yet.{" "}
          <Link href="/onboarding" className="font-medium underline underline-offset-2">
            Set up your channel
          </Link>
        </p>
      </Notice>
    );
  }

  const used = parse.defaults_used;
  const cost = costView(
    parse.estimated_cost_micro_usd,
    brief.approval_policy?.spend_auto_approve_micro_usd,
  );
  const mockProviders = parse.providers.filter((p) => p.tier === "mock").length;
  const count = brief.count ?? 1;
  const locked = state === "created" || state === "discarded" || state === "creating";

  async function confirm() {
    if (!brief) return;
    setState("creating");
    setError(null);
    try {
      const result = await api.createBrief(brief, key);
      setCreated(result);
      setState("created");
      onCreated();
      toast.show({
        tone: "success",
        title: `Started ${result.runs.length} ${result.runs.length === 1 ? "video" : "videos"}`,
        description: "Follow their progress in the production queue.",
      });
    } catch (caught) {
      setError(caught);
      setState("preview");
    }
  }

  const rows: { label: string; value: string; field: string }[] = [
    { label: "Videos", value: String(count), field: "count" },
    { label: "Length", value: `${brief.target_seconds ?? 45} seconds`, field: "target_seconds" },
    { label: "Style", value: brief.style || "Not set", field: "style" },
    { label: "Niche", value: brief.niche || "Not set", field: "niche" },
    { label: "Language", value: languageLabel(brief.language), field: "language" },
    {
      label: "Budget cap",
      value:
        brief.budget_limit_micro_usd != null
          ? `${formatUsd(brief.budget_limit_micro_usd)} for this brief`
          : "Your per-video budget applies",
      field: "budget_limit",
    },
    { label: "Deadline", value: formatDeadline(brief.deadline), field: "deadline" },
  ];

  return (
    <Card className="overflow-hidden" aria-label="Brief preview">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-3">
        <p className="text-sm font-semibold text-fg">Production brief</p>
        {state === "created" ? (
          <Badge tone="success">Created</Badge>
        ) : state === "discarded" ? (
          <Badge>Discarded</Badge>
        ) : (
          <Badge tone="info">Not started</Badge>
        )}
      </div>

      <div className="space-y-5 p-5">
        <blockquote className="border-l-2 border-border-strong pl-3 text-sm text-muted">
          {brief.prompt}
        </blockquote>

        {state === "editing" ? (
          <EditBrief
            brief={brief}
            onCancel={() => setState("preview")}
            onApply={(next) => {
              setBrief(next);
              setState("preview");
            }}
          />
        ) : (
          <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
            {rows.map((row) => {
              const source = defaultSource(row.field, used);
              return (
                <div key={row.label} className="flex flex-col">
                  <dt className="text-xs font-medium tracking-wide text-muted uppercase">
                    {row.label}
                  </dt>
                  <dd className="flex flex-wrap items-center gap-2 text-sm text-fg">
                    {row.value}
                    {source ? <span className="text-xs text-muted">({source})</span> : null}
                  </dd>
                </div>
              );
            })}
          </dl>
        )}

        <div className="rounded-lg bg-surface-2 p-4">
          <p className="text-xs font-medium tracking-wide text-muted uppercase">Estimated cost</p>
          <p className="mt-1 text-lg font-semibold text-fg tabular-nums">{cost.label}</p>
          <p className="mt-1 text-sm text-muted">{cost.detail}</p>
          {mockProviders > 0 ? (
            <p className="mt-2 flex flex-wrap items-center gap-2 text-sm text-muted">
              <MockBadge /> {mockProviders} of {parse.providers.length} providers are mocks: the
              videos will be labelled test renders.
            </p>
          ) : null}
        </div>

        {error ? <ErrorState error={error} compact /> : null}

        {state === "created" && created ? (
          <div className="space-y-3 rounded-lg border border-border p-4">
            <p className="flex items-center gap-2 text-sm font-medium text-success-fg">
              <CheckCircle2 aria-hidden="true" className="size-4" />
              Started {created.runs.length} {created.runs.length === 1 ? "video" : "videos"}
            </p>
            <ul className="flex flex-wrap gap-2 text-xs text-muted">
              {created.runs.map((run) => (
                <li key={run.id} className="rounded-md bg-surface-2 px-2 py-1 font-mono">
                  Run {shortId(run.id)}
                </li>
              ))}
            </ul>
            <Button asChild variant="secondary" size="sm">
              <Link href="/queue">
                <ListVideo aria-hidden="true" className="size-4" />
                Watch progress in the queue
              </Link>
            </Button>
          </div>
        ) : null}

        {!locked && state !== "editing" ? (
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => void confirm()}>
              Create {count} {count === 1 ? "video" : "videos"}
            </Button>
            <Button variant="secondary" onClick={() => setState("editing")}>
              Adjust details
            </Button>
            <Button variant="ghost" onClick={() => setState("discarded")}>
              Discard
            </Button>
          </div>
        ) : null}
        {state === "creating" ? (
          <Button loading disabled>
            Creating…
          </Button>
        ) : null}
      </div>
    </Card>
  );
}

function EditBrief({
  brief,
  onApply,
  onCancel,
}: {
  brief: BriefCreate;
  onApply: (b: BriefCreate) => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<BriefForm>(() => briefToForm(brief));
  const [errors, setErrors] = useState<BriefFormErrors>({});
  const set = <K extends keyof BriefForm>(key: K, value: BriefForm[K]) => {
    setForm((f) => ({ ...f, [key]: value }));
    setErrors((e) => ({ ...e, [key]: undefined }));
  };

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = formToBrief(form, brief);
    if (!result.ok) {
      setErrors(result.errors);
      return;
    }
    onApply(result.brief);
  }

  const languages = LANGUAGES.some((l) => l.code === form.language)
    ? LANGUAGES
    : [...LANGUAGES, { code: form.language, label: form.language }];

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-4" aria-label="Adjust the brief">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Number of videos" description="1 to 10" error={errors.count}>
          <Input
            type="number"
            inputMode="numeric"
            min={1}
            max={10}
            value={form.count}
            onChange={(e) => set("count", e.target.value)}
          />
        </Field>
        <Field label="Length (seconds)" description="15 to 180" error={errors.targetSeconds}>
          <Input
            type="number"
            inputMode="numeric"
            min={15}
            max={180}
            value={form.targetSeconds}
            onChange={(e) => set("targetSeconds", e.target.value)}
          />
        </Field>
        <Field label="Style" hint="optional" error={errors.style}>
          <Input
            value={form.style}
            onChange={(e) => set("style", e.target.value)}
            maxLength={200}
          />
        </Field>
        <Field label="Niche" hint="optional" error={errors.niche}>
          <Input
            value={form.niche}
            onChange={(e) => set("niche", e.target.value)}
            maxLength={200}
          />
        </Field>
        <Field label="Language" error={errors.language}>
          <Select value={form.language} onChange={(e) => set("language", e.target.value)}>
            {languages.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Budget cap for this brief (USD)"
          hint="optional"
          description="Leave empty to use only your per-video budget."
          error={errors.budgetCap}
        >
          <Input
            inputMode="decimal"
            value={form.budgetCap}
            onChange={(e) => set("budgetCap", e.target.value)}
          />
        </Field>
        <Field label="Deadline" hint="optional" error={errors.deadline} className="sm:col-span-2">
          <Input
            type="datetime-local"
            value={form.deadline}
            onChange={(e) => set("deadline", e.target.value)}
          />
        </Field>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="submit">Apply changes</Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
