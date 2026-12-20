import { describe, expect, it, vi } from "vitest";

import {
  type EventSourceLike,
  RunEventStream,
  describeEvent,
  eventsUrl,
  parseRunEvent,
  parseStreamEnd,
} from "./sse";

class FakeSource implements EventSourceLike {
  listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>();
  onerror: ((event: Event) => void) | null = null;
  readyState = 1;
  closed = false;
  constructor(readonly url: string) {}
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  emit(type: string, data: unknown) {
    const payload = typeof data === "string" ? data : JSON.stringify(data);
    for (const listener of this.listeners.get(type) ?? [])
      listener({ data: payload } as MessageEvent<string>);
  }
}

const event = (
  seq: number,
  type = "step.started",
  data: Record<string, unknown> = { step: "research", attempt: 1 },
) => ({
  seq,
  type,
  data,
  created_at: "2026-12-19T10:00:00+00:00",
});

function setup(afterSeq = 0) {
  const sources: FakeSource[] = [];
  const handlers = { onEvent: vi.fn(), onEnd: vi.fn(), onFailure: vi.fn() };
  const stream = new RunEventStream(
    "run-1",
    handlers,
    (url) => {
      const source = new FakeSource(url);
      sources.push(source);
      return source;
    },
    afterSeq,
  );
  return { sources, handlers, stream };
}

describe("parsing", () => {
  it("accepts well-formed events and rejects the rest", () => {
    expect(parseRunEvent(JSON.stringify(event(1)))).toMatchObject({ seq: 1, type: "step.started" });
    expect(parseRunEvent(JSON.stringify({ ...event(1), data: undefined }))).toMatchObject({
      data: {},
    });
    expect(parseRunEvent("{not json")).toBeNull();
    expect(parseRunEvent(JSON.stringify({ seq: -1, type: "x", created_at: "t" }))).toBeNull();
    expect(parseStreamEnd('{"status":"canceled"}')).toBe("canceled");
    expect(parseStreamEnd("{}")).toBeNull();
    expect(parseStreamEnd("nope")).toBeNull();
  });

  it("builds the resume URL", () => {
    expect(eventsUrl("r 1", 0)).toBe("/api/v1/runs/r%201/events");
    expect(eventsUrl("r1", 7)).toBe("/api/v1/runs/r1/events?after=7");
  });
});

describe("RunEventStream", () => {
  it("delivers events in order and ignores repeats", () => {
    const { sources, handlers, stream } = setup();
    stream.start();
    stream.start(); // idempotent
    expect(sources).toHaveLength(1);
    const source = sources[0]!;
    source.emit("step.started", event(1));
    source.emit("step.succeeded", event(2, "step.succeeded"));
    source.emit("step.started", event(2)); // a replay after reconnect
    source.emit("message", event(3, "run.created", {}));
    source.emit("step.started", "garbage");
    expect(handlers.onEvent.mock.calls.map(([e]) => e.seq)).toEqual([1, 2, 3]);
    expect(stream.cursor).toBe(3);
  });

  it("resumes after the API's stream time limit while the run is still processing", () => {
    const { sources, handlers, stream } = setup(4);
    stream.start();
    expect(sources[0]!.url).toBe("/api/v1/runs/run-1/events?after=4");
    sources[0]!.emit(
      "run.status_changed",
      event(5, "run.status_changed", { from: "a", to: "rendering" }),
    );
    sources[0]!.emit("stream.end", { status: "rendering" });
    expect(sources[0]!.closed).toBe(true);
    expect(sources).toHaveLength(2);
    expect(sources[1]!.url).toBe("/api/v1/runs/run-1/events?after=5");
    expect(handlers.onEnd).not.toHaveBeenCalled();
    sources[1]!.emit("stream.end", { status: "awaiting_publish_approval" });
    expect(handlers.onEnd).toHaveBeenCalledWith("awaiting_publish_approval");
    expect(sources).toHaveLength(2);
  });

  it("reports a permanent failure but not a reconnect", () => {
    const { sources, handlers, stream } = setup();
    stream.start();
    const source = sources[0]!;
    source.readyState = 0; // CONNECTING: the browser is retrying by itself
    source.onerror?.(new Event("error"));
    expect(handlers.onFailure).not.toHaveBeenCalled();
    source.readyState = 2; // CLOSED: given up (for example 401)
    source.onerror?.(new Event("error"));
    expect(handlers.onFailure).toHaveBeenCalledTimes(1);
  });

  it("stops cleanly and never restarts", () => {
    const { sources, handlers, stream } = setup();
    stream.start();
    stream.stop();
    expect(sources[0]!.closed).toBe(true);
    sources[0]!.onerror?.(new Event("error"));
    stream.start();
    expect(sources).toHaveLength(1);
    expect(handlers.onFailure).not.toHaveBeenCalled();
  });
});

describe("describeEvent", () => {
  it.each([
    [event(1, "run.created", {}), "Run created"],
    [event(1, "run.status_changed", { to: "rendering" }), "Now: Rendering"],
    [event(1, "run.status_changed", {}), "Status changed"],
    [event(1, "step.started", { step: "qa", attempt: 2 }), "Quality check started (attempt 2)"],
    [event(1, "step.succeeded", { step: "script" }), "Script done"],
    [event(1, "step.failed", { step: "render", attempt: 1 }), "Render failed"],
    [event(1, "step.skipped", { step: "narrate" }), "Narration already done, skipped"],
    [event(1, "asset.ready", { kind: "scene_image" }), "scene image ready"],
    [event(1, "asset.ready", {}), "Media ready"],
    [event(1, "run.spend_approval_required", {}), "Waiting for your spend approval"],
    [event(1, "run.spend_decided", { decision: "rejected" }), "Spend rejected"],
    [event(1, "run.spend_decided", { decision: "approved" }), "Spend approved"],
    [event(1, "render.ready", {}), "Video rendered"],
    [event(1, "qa.completed", { verdict: "warn" }), "Quality check: warn"],
    [event(1, "qa.completed", {}), "Quality check finished"],
    [event(1, "run.approved", {}), "Approved"],
    [event(1, "approval.invalidated", {}), "Approval withdrawn after an edit"],
    [event(1, "revision.created", {}), "New revision saved"],
    [event(1, "run.retried", {}), "Retry started"],
    [event(1, "something.new", {}), "something.new"],
  ])("%#", (e, text) => {
    expect(describeEvent(e)).toBe(text);
  });
});
