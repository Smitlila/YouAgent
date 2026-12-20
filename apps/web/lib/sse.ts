/**
 * Live run progress over server-sent events (`GET /api/v1/runs/{id}/events`, D-046).
 *
 * The API replays events after a cursor and closes the stream with `stream.end` once the run
 * stops processing, or after five minutes. `RunEventStream` resumes from the last `seq` when
 * the stream ends while the run is still processing, so no event is skipped or repeated.
 */
import { z } from "zod";

import { isProcessing, statusInfo, stepLabel } from "@/lib/runs";

/** Every event type the API emits (backend/workflows/events.py) plus the stream terminator. */
export const RUN_EVENT_TYPES = [
  "run.created",
  "run.status_changed",
  "step.started",
  "step.succeeded",
  "step.failed",
  "step.skipped",
  "asset.ready",
  "run.spend_approval_required",
  "run.spend_decided",
  "render.ready",
  "qa.completed",
  "run.approved",
  "approval.invalidated",
  "revision.created",
  "run.retried",
] as const;

export const STREAM_END = "stream.end";

const runEventSchema = z.object({
  seq: z.number().int().nonnegative(),
  type: z.string().min(1).max(100),
  data: z.record(z.string(), z.unknown()).default({}),
  created_at: z.string(),
});

export type RunEvent = z.infer<typeof runEventSchema>;

const streamEndSchema = z.object({ status: z.string() });

/** Parses one event's `data:` payload; null for anything malformed (never trusted blindly). */
export function parseRunEvent(raw: string): RunEvent | null {
  try {
    const parsed = runEventSchema.safeParse(JSON.parse(raw));
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

export function parseStreamEnd(raw: string): string | null {
  try {
    const parsed = streamEndSchema.safeParse(JSON.parse(raw));
    return parsed.success ? parsed.data.status : null;
  } catch {
    return null;
  }
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.length <= 200 ? value : null;
}

/** One line of plain language for the activity log and screen-reader announcements. */
export function describeEvent(event: RunEvent): string {
  const d = event.data;
  const step = stepLabel(text(d.step));
  const attempt = typeof d.attempt === "number" && d.attempt > 1 ? ` (attempt ${d.attempt})` : "";
  switch (event.type) {
    case "run.created":
      return "Run created";
    case "run.status_changed": {
      const to = text(d.to);
      return to ? `Now: ${statusInfo(to).label}` : "Status changed";
    }
    case "step.started":
      return `${step} started${attempt}`;
    case "step.succeeded":
      return `${step} done`;
    case "step.failed":
      return `${step} failed${attempt}`;
    case "step.skipped":
      return `${step} already done, skipped`;
    case "asset.ready": {
      const kind = text(d.kind);
      return kind ? `${kind.replaceAll("_", " ")} ready` : "Media ready";
    }
    case "run.spend_approval_required":
      return "Waiting for your spend approval";
    case "run.spend_decided":
      return d.decision === "rejected" ? "Spend rejected" : "Spend approved";
    case "render.ready":
      return "Video rendered";
    case "qa.completed": {
      const verdict = text(d.verdict);
      return verdict ? `Quality check: ${verdict}` : "Quality check finished";
    }
    case "run.approved":
      return "Approved";
    case "approval.invalidated":
      return "Approval withdrawn after an edit";
    case "revision.created":
      return "New revision saved";
    case "run.retried":
      return "Retry started";
    default:
      return event.type;
  }
}

/** The subset of `EventSource` this module uses (a fake one stands in for it in tests). */
export interface EventSourceLike {
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void;
  close(): void;
  onerror: ((event: Event) => void) | null;
  readonly readyState: number;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

const CLOSED = 2;

export interface RunEventStreamHandlers {
  onEvent: (event: RunEvent) => void;
  /** The run stopped processing (waiting for the owner, or finished). */
  onEnd: (status: string) => void;
  /** The stream failed for good (for example the session expired); fall back to polling. */
  onFailure: () => void;
}

export function eventsUrl(runId: string, afterSeq: number): string {
  const base = `/api/v1/runs/${encodeURIComponent(runId)}/events`;
  return afterSeq > 0 ? `${base}?after=${afterSeq}` : base;
}

export class RunEventStream {
  private source: EventSourceLike | null = null;
  private lastSeq: number;
  private stopped = false;

  constructor(
    private readonly runId: string,
    private readonly handlers: RunEventStreamHandlers,
    private readonly factory: EventSourceFactory = (url) => new EventSource(url),
    afterSeq = 0,
  ) {
    this.lastSeq = afterSeq;
  }

  get cursor(): number {
    return this.lastSeq;
  }

  start(): void {
    if (this.stopped || this.source) return;
    const source = this.factory(eventsUrl(this.runId, this.lastSeq));
    this.source = source;
    const onMessage = (message: MessageEvent<string>) => {
      const event = parseRunEvent(message.data);
      // The browser resumes with Last-Event-ID after a network error; guard against repeats.
      if (!event || event.seq <= this.lastSeq) return;
      this.lastSeq = event.seq;
      this.handlers.onEvent(event);
    };
    for (const type of RUN_EVENT_TYPES) source.addEventListener(type, onMessage);
    source.addEventListener("message", onMessage);
    source.addEventListener(STREAM_END, (message) => {
      const status = parseStreamEnd(message.data) ?? "";
      this.closeSource();
      if (isProcessing(status)) {
        this.start(); // the API's stream time limit, not the end of the run: resume
      } else {
        this.handlers.onEnd(status);
      }
    });
    source.onerror = () => {
      // CONNECTING means the browser is already reconnecting; CLOSED means it gave up.
      if (source.readyState === CLOSED && this.source === source) {
        this.closeSource();
        if (!this.stopped) this.handlers.onFailure();
      }
    };
  }

  stop(): void {
    this.stopped = true;
    this.closeSource();
  }

  private closeSource(): void {
    this.source?.close();
    this.source = null;
  }
}
