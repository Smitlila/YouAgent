import { describe, expect, it } from "vitest";

import {
  PROCESSING,
  QUEUE_FILTERS,
  RUN_STATUSES,
  STAGES,
  isProcessing,
  pickLiveRuns,
  runProgress,
  shortId,
  stageIndex,
  statusInfo,
  stepLabel,
} from "./runs";

describe("run statuses", () => {
  it("mirror the backend's state list and PROCESSING set", () => {
    // backend/domain/enums.py RunStatus and backend/workflows/state_machine.py PROCESSING
    expect(RUN_STATUSES).toHaveLength(17);
    expect([...PROCESSING].sort()).toEqual([
      "generating",
      "quality_review",
      "queued",
      "rendering",
      "researching",
      "scripting",
      "storyboarding",
    ]);
  });

  it("have a label, tone and group for every status", () => {
    for (const status of RUN_STATUSES) {
      const info = statusInfo(status);
      expect(info.label.length).toBeGreaterThan(0);
      expect(info.description.length).toBeGreaterThan(0);
    }
    expect(statusInfo("awaiting_publish_approval")).toMatchObject({
      label: "Ready for review",
      group: "needs_you",
    });
    expect(statusInfo("future_state")).toMatchObject({ label: "future state", tone: "neutral" });
  });

  it("know which runs are processing", () => {
    expect(isProcessing("rendering")).toBe(true);
    expect(isProcessing("awaiting_spend_approval")).toBe(false);
    expect(isProcessing("nonsense")).toBe(false);
  });

  it("put every status in exactly one queue filter (besides All)", () => {
    const filtered = QUEUE_FILTERS.filter((f) => f.key !== "all").flatMap((f) => [...f.statuses]);
    expect(new Set(filtered).size).toBe(filtered.length);
    expect([...filtered].sort()).toEqual([...RUN_STATUSES].sort());
  });
});

describe("progress", () => {
  it("runs from 0 to 100 through the pipeline", () => {
    expect(runProgress("queued")).toBe(0);
    expect(runProgress("rendering")).toBe(Math.round((5 / (STAGES.length - 1)) * 100));
    expect(runProgress("awaiting_publish_approval")).toBe(100);
    expect(runProgress("failed")).toBeNull();
    expect(runProgress("bogus")).toBeNull();
    expect(stageIndex("awaiting_spend_approval")).toBe(3);
    expect(stageIndex("canceled")).toBeNull();
    expect(stageIndex("bogus")).toBeNull();
  });
});

describe("steps", () => {
  it("label known steps and degrade gracefully", () => {
    expect(stepLabel("qa")).toBe("Quality check");
    expect(stepLabel("new_step")).toBe("new step");
    expect(stepLabel(null)).toBe("—");
  });
});

describe("pickLiveRuns", () => {
  const run = (id: string, status: string, created_at: string) => ({ id, status, created_at });
  it("streams the newest processing runs only, up to the limit", () => {
    const runs = [
      run("a", "rendering", "2026-12-19T10:00:00Z"),
      run("b", "researching", "2026-12-19T10:03:00Z"),
      run("c", "awaiting_publish_approval", "2026-12-19T10:04:00Z"),
      run("d", "queued", "2026-12-19T10:02:00Z"),
      run("e", "scripting", "2026-12-19T10:01:00Z"),
    ];
    expect([...pickLiveRuns(runs)]).toEqual(["b", "d", "e"]);
    expect([...pickLiveRuns(runs, 1)]).toEqual(["b"]);
    expect(pickLiveRuns([]).size).toBe(0);
  });
  it("is stable for equal timestamps", () => {
    const same = "2026-12-19T10:00:00Z";
    expect([...pickLiveRuns([run("x", "queued", same), run("y", "queued", same)])]).toEqual([
      "x",
      "y",
    ]);
  });
});

describe("shortId", () => {
  it("takes the last six characters", () => {
    expect(shortId("0193f1c2-aaaa-7bbb-8ccc-1234567890ab")).toBe("7890ab");
  });
});
