/**
 * How the UI presents workflow runs. Mirrors backend/workflows/state_machine.py (statuses,
 * the PROCESSING set) and backend/domain/enums.py (steps, stop reasons); the unit tests pin
 * the lists so a backend change is noticed.
 */

export const RUN_STATUSES = [
  "queued",
  "researching",
  "scripting",
  "storyboarding",
  "awaiting_spend_approval",
  "generating",
  "rendering",
  "quality_review",
  "awaiting_publish_approval",
  "approved",
  "scheduled",
  "uploading",
  "published",
  "failed",
  "canceled",
  "blocked",
  "upload_unknown",
] as const;

export type RunStatus = (typeof RUN_STATUSES)[number];

/** A worker is (or should be) working on these runs (backend PROCESSING). */
export const PROCESSING: ReadonlySet<RunStatus> = new Set<RunStatus>([
  "queued",
  "researching",
  "scripting",
  "storyboarding",
  "generating",
  "rendering",
  "quality_review",
]);

export type Tone = "neutral" | "info" | "success" | "warning" | "danger";
export type RunGroup = "active" | "needs_you" | "done" | "stopped";

interface StatusInfo {
  label: string;
  tone: Tone;
  group: RunGroup;
  description: string;
}

const STATUS: Record<RunStatus, StatusInfo> = {
  queued: {
    label: "Queued",
    tone: "neutral",
    group: "active",
    description: "Waiting for a worker.",
  },
  researching: {
    label: "Researching",
    tone: "info",
    group: "active",
    description: "Finding sources and checking claims.",
  },
  scripting: {
    label: "Writing script",
    tone: "info",
    group: "active",
    description: "Writing the hook, story and payoff.",
  },
  storyboarding: {
    label: "Storyboarding",
    tone: "info",
    group: "active",
    description: "Planning scenes, visuals and timing.",
  },
  awaiting_spend_approval: {
    label: "Needs spend approval",
    tone: "warning",
    group: "needs_you",
    description: "The cost is above your auto-approve limit. Approve or reject it.",
  },
  generating: {
    label: "Generating media",
    tone: "info",
    group: "active",
    description: "Making narration and visuals.",
  },
  rendering: {
    label: "Rendering",
    tone: "info",
    group: "active",
    description: "Editing the video and captions.",
  },
  quality_review: {
    label: "Quality check",
    tone: "info",
    group: "active",
    description: "Checking the video, sources and metadata.",
  },
  awaiting_publish_approval: {
    label: "Ready for review",
    tone: "success",
    group: "needs_you",
    description: "The video is ready. Review and approve it.",
  },
  approved: {
    label: "Approved",
    tone: "success",
    group: "done",
    description: "Approved for publishing.",
  },
  scheduled: {
    label: "Scheduled",
    tone: "success",
    group: "done",
    description: "Scheduled for upload.",
  },
  uploading: {
    label: "Uploading",
    tone: "info",
    group: "active",
    description: "Uploading to YouTube.",
  },
  published: {
    label: "Published",
    tone: "success",
    group: "done",
    description: "Uploaded to YouTube.",
  },
  failed: {
    label: "Failed",
    tone: "danger",
    group: "stopped",
    description: "An error stopped the run. You can retry it.",
  },
  canceled: {
    label: "Canceled",
    tone: "neutral",
    group: "stopped",
    description: "Stopped. Nothing more will run.",
  },
  blocked: {
    label: "Blocked",
    tone: "warning",
    group: "stopped",
    description: "The run needs you before it can continue.",
  },
  upload_unknown: {
    label: "Upload unclear",
    tone: "warning",
    group: "stopped",
    description: "The upload outcome is being checked before any retry.",
  },
};

export function isRunStatus(value: string): value is RunStatus {
  return (RUN_STATUSES as readonly string[]).includes(value);
}

export function statusInfo(status: string): StatusInfo {
  return isRunStatus(status)
    ? STATUS[status]
    : { label: status.replaceAll("_", " "), tone: "neutral", group: "stopped", description: "" };
}

export function isProcessing(status: string): boolean {
  return isRunStatus(status) && PROCESSING.has(status);
}

/** The creative pipeline as the owner sees it; the last stage is "ready for review". */
export const STAGES = [
  { key: "queued", label: "Queued" },
  { key: "researching", label: "Research" },
  { key: "scripting", label: "Script" },
  { key: "storyboarding", label: "Storyboard" },
  { key: "generating", label: "Media" },
  { key: "rendering", label: "Render" },
  { key: "quality_review", label: "Quality" },
  { key: "awaiting_publish_approval", label: "Review" },
] as const;

const STAGE_INDEX: Partial<Record<RunStatus, number>> = {
  queued: 0,
  researching: 1,
  scripting: 2,
  storyboarding: 3,
  awaiting_spend_approval: 3,
  generating: 4,
  rendering: 5,
  quality_review: 6,
  awaiting_publish_approval: 7,
  approved: 7,
  scheduled: 7,
  uploading: 7,
  published: 7,
};

/**
 * Progress through the pipeline, 0–100, or null for stopped runs (their stage is shown by
 * the last step instead). A stage counts as done once the run has moved past it.
 */
export function runProgress(status: string): number | null {
  if (!isRunStatus(status)) return null;
  const index = STAGE_INDEX[status];
  if (index === undefined) return null;
  return Math.round((index / (STAGES.length - 1)) * 100);
}

export function stageIndex(status: string): number | null {
  return isRunStatus(status) ? (STAGE_INDEX[status] ?? null) : null;
}

const STEP_LABELS: Record<string, string> = {
  research: "Research",
  script: "Script",
  storyboard: "Storyboard",
  spend_gate: "Spend check",
  narrate: "Narration",
  align: "Caption timing",
  retime: "Scene timing",
  visuals: "Visuals",
  render: "Render",
  qa: "Quality check",
};

export function stepLabel(step: string | null | undefined): string {
  if (!step) return "—";
  return STEP_LABELS[step] ?? step.replaceAll("_", " ");
}

/** The queue's filter tabs. */
export const QUEUE_FILTERS = [
  { key: "active", label: "In progress", statuses: [...PROCESSING, "uploading"] },
  {
    key: "needs_you",
    label: "Needs you",
    statuses: ["awaiting_spend_approval", "awaiting_publish_approval"],
  },
  { key: "done", label: "Done", statuses: ["approved", "scheduled", "published"] },
  {
    key: "stopped",
    label: "Stopped",
    statuses: ["failed", "canceled", "blocked", "upload_unknown"],
  },
  { key: "all", label: "All", statuses: [] },
] as const satisfies readonly { key: string; label: string; statuses: readonly RunStatus[] }[];

export type QueueFilterKey = (typeof QUEUE_FILTERS)[number]["key"];

/**
 * Browsers allow about six connections per origin over HTTP/1.1, so only a few processing
 * runs get a live event stream; the rest are refreshed by polling the run list (D-050).
 */
export const MAX_LIVE_STREAMS = 3;

export function pickLiveRuns<T extends { id: string; status: string; created_at: string }>(
  runs: readonly T[],
  max = MAX_LIVE_STREAMS,
): Set<string> {
  const processing = runs
    .filter((run) => isProcessing(run.status))
    .sort((a, b) => (a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0));
  return new Set(processing.slice(0, max).map((run) => run.id));
}

/** Short run reference for headings: the UUIDv7's last 6 characters. */
export function shortId(id: string): string {
  return id.slice(-6);
}
