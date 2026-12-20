"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Bot, ListVideo, Send, Sparkles, User } from "lucide-react";
import Link from "next/link";
import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";

import { PageHeader } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Field, Textarea } from "@/components/ui/field";
import { ErrorState } from "@/components/ui/states";
import { keys, useChannels } from "@/hooks/queries";
import { api } from "@/lib/api/client";
import type { ParseOut } from "@/lib/brief";

import { BriefPreview } from "./brief-preview";

const EXAMPLES = [
  "Create two original science Shorts for tomorrow, using a cinematic style and a $5 total cap.",
  "One 30-second Short about why octopuses have three hearts.",
  "Three history Shorts about ancient inventions in a documentary style.",
];

type Message =
  | { id: number; role: "owner"; text: string }
  | { id: number; role: "assistant"; kind: "preview"; parse: ParseOut }
  | { id: number; role: "assistant"; kind: "error"; error: unknown; prompt: string };

export function AssistantView() {
  const channels = useChannels();
  const queryClient = useQueryClient();
  const [messages, setMessages] = useState<Message[]>([]);
  const [prompt, setPrompt] = useState("");
  const [inputError, setInputError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const nextId = useRef(1);
  const endRef = useRef<HTMLDivElement>(null);
  const channelId = channels.data?.[0]?.id;

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [messages.length, pending]);

  async function send(text: string) {
    const trimmed = text.trim();
    if (trimmed.length < 3) {
      setInputError("Describe the video in at least 3 characters.");
      return;
    }
    if (trimmed.length > 2000) {
      setInputError("Keep the request under 2000 characters.");
      return;
    }
    setInputError(null);
    setPending(true);
    setPrompt("");
    setMessages((m) => [...m, { id: nextId.current++, role: "owner", text: trimmed }]);
    try {
      const parse = await api.parse({ prompt: trimmed, channel_id: channelId ?? null });
      setMessages((m) => [
        ...m,
        { id: nextId.current++, role: "assistant", kind: "preview", parse },
      ]);
    } catch (error) {
      setMessages((m) => [
        ...m,
        { id: nextId.current++, role: "assistant", kind: "error", error, prompt: trimmed },
      ]);
    } finally {
      setPending(false);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void send(prompt);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send(prompt);
    }
  }

  return (
    <>
      <PageHeader
        title="Assistant"
        description="Describe the videos you want. YouAgent turns your request into a production brief with a cost estimate, and nothing starts until you confirm. It never runs commands from chat."
      />

      <div className="space-y-6">
        <section aria-label="Conversation" className="space-y-4">
          {messages.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border-strong p-6">
              <p className="flex items-center gap-2 text-sm font-medium text-fg">
                <Sparkles aria-hidden="true" className="size-4 text-accent-soft-fg" />
                Try one of these
              </p>
              <ul className="mt-3 flex flex-col gap-2">
                {EXAMPLES.map((example) => (
                  <li key={example}>
                    <button
                      type="button"
                      onClick={() => setPrompt(example)}
                      className="w-full rounded-lg border border-border bg-surface px-3 py-2 text-left text-sm text-fg hover:bg-surface-2"
                    >
                      {example}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <ol className="space-y-4" aria-live="polite" aria-relevant="additions">
            {messages.map((message) => (
              <li key={message.id} className="flex gap-3">
                <span
                  aria-hidden="true"
                  className="flex size-8 shrink-0 items-center justify-center rounded-full bg-surface-2 text-muted"
                >
                  {message.role === "owner" ? (
                    <User className="size-4" />
                  ) : (
                    <Bot className="size-4" />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="sr-only">{message.role === "owner" ? "You said:" : "YouAgent:"}</p>
                  {message.role === "owner" ? (
                    <p className="rounded-xl bg-accent-soft px-4 py-3 text-sm whitespace-pre-wrap text-accent-soft-fg">
                      {message.text}
                    </p>
                  ) : message.kind === "preview" ? (
                    <BriefPreview
                      parse={message.parse}
                      onCreated={() => {
                        void queryClient.invalidateQueries({ queryKey: keys.runs });
                      }}
                    />
                  ) : (
                    <ErrorState
                      error={message.error}
                      onRetry={() => void send(message.prompt)}
                      compact
                    />
                  )}
                </div>
              </li>
            ))}
          </ol>
          {pending ? (
            <p role="status" className="flex items-center gap-2 pl-11 text-sm text-muted">
              <Bot aria-hidden="true" className="size-4" /> Preparing a brief…
            </p>
          ) : null}
          <div ref={endRef} />
        </section>

        <form
          onSubmit={onSubmit}
          className="sticky bottom-4 rounded-xl border border-border bg-surface p-4 shadow-lg"
          noValidate
        >
          <Field
            label="Your request"
            description="Enter sends, Shift+Enter adds a line. You can mention how many videos, the length, a style, a budget cap and a deadline."
            error={inputError}
          >
            <Textarea
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={onKeyDown}
              rows={2}
              maxLength={2000}
              placeholder="Create two original science Shorts for tomorrow…"
            />
          </Field>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <Link
              href="/queue"
              className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-fg"
            >
              <ListVideo aria-hidden="true" className="size-4" />
              Production queue
            </Link>
            <Button type="submit" loading={pending}>
              <Send aria-hidden="true" className="size-4" />
              Preview brief
            </Button>
          </div>
        </form>
      </div>
    </>
  );
}
