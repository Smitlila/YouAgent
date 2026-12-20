"use client";

import { Plus, X } from "lucide-react";
import { type KeyboardEvent, useState } from "react";

import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/field";
import { dedupeTopics, topicSchema } from "@/lib/onboarding";

/** Prohibited topics: type one, press Enter or "Add"; each chip has its own remove button. */
export function TopicList({
  topics,
  onChange,
  error,
}: {
  topics: string[];
  onChange: (topics: string[]) => void;
  error?: string | undefined;
}) {
  const [draft, setDraft] = useState("");
  const [draftError, setDraftError] = useState<string | null>(null);

  function add() {
    const parsed = topicSchema.safeParse(draft);
    if (!parsed.success) {
      setDraftError(parsed.error.issues[0]?.message ?? "Invalid topic.");
      return;
    }
    if (topics.length >= 50) {
      setDraftError("At most 50 topics.");
      return;
    }
    onChange(dedupeTopics([...topics, parsed.data]));
    setDraft("");
    setDraftError(null);
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      event.preventDefault(); // add the topic instead of submitting the step
      add();
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex items-end gap-2">
        <Field
          label="Add a topic to avoid"
          description="For example: medical advice, gambling, a competitor's name. Press Enter to add."
          error={draftError ?? error}
          className="flex-1"
        >
          <Input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
            maxLength={100}
          />
        </Field>
        <Button variant="secondary" onClick={add} aria-label="Add topic">
          <Plus aria-hidden="true" className="size-4" />
          Add
        </Button>
      </div>
      {topics.length === 0 ? (
        <p className="text-sm text-muted">No prohibited topics yet. You can add them any time.</p>
      ) : (
        <ul aria-label="Prohibited topics" className="flex flex-wrap gap-2">
          {topics.map((topic) => (
            <li
              key={topic}
              className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-2 py-1 pr-1 pl-3 text-sm text-fg"
            >
              {topic}
              <button
                type="button"
                onClick={() => onChange(topics.filter((t) => t !== topic))}
                aria-label={`Remove topic ${topic}`}
                className="rounded-full p-1 text-muted hover:bg-surface hover:text-fg"
              >
                <X aria-hidden="true" className="size-3.5" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
