/**
 * API errors as the UI sees them. The API always answers errors with the envelope
 * `{"error": {code, message, details, correlation_id}}` (docs/API.md); the proxy uses the same
 * envelope when the API cannot be reached.
 */

export type ErrorCode =
  | "validation_error"
  | "unauthenticated"
  | "forbidden"
  | "not_found"
  | "precondition_required"
  | "stale_revision"
  | "invalid_transition"
  | "conflict"
  | "approval_required"
  | "provider_disabled"
  | "budget_exceeded"
  | "pricing_unknown"
  | "payload_too_large"
  | "internal_error"
  | "rate_limited"
  | "service_unavailable"
  | "network_error"
  | "unexpected_response";

export class ApiError extends Error {
  readonly status: number;
  readonly code: ErrorCode | string;
  readonly details: unknown;
  readonly correlationId: string | null;
  readonly retryAfterSeconds: number | null;

  constructor(init: {
    status: number;
    code: ErrorCode | string;
    message: string;
    details?: unknown;
    correlationId?: string | null;
    retryAfterSeconds?: number | null;
  }) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.details = init.details ?? null;
    this.correlationId = init.correlationId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Seconds from a `Retry-After` header (delta-seconds form only; dates are ignored). */
export function parseRetryAfter(value: string | null): number | null {
  if (value === null || !/^\d{1,6}$/.test(value.trim())) return null;
  return Number.parseInt(value.trim(), 10);
}

/** Builds an ApiError from a failed response's status, parsed body and headers. */
export function toApiError(status: number, body: unknown, headers?: Headers): ApiError {
  const retryAfterSeconds = parseRetryAfter(headers?.get("retry-after") ?? null);
  const headerCorrelation = headers?.get("x-correlation-id") ?? null;
  const envelope = isRecord(body) && isRecord(body.error) ? body.error : null;
  if (envelope && typeof envelope.code === "string" && typeof envelope.message === "string") {
    return new ApiError({
      status,
      code: envelope.code,
      message: envelope.message,
      details: envelope.details,
      correlationId:
        typeof envelope.correlation_id === "string" ? envelope.correlation_id : headerCorrelation,
      retryAfterSeconds,
    });
  }
  return new ApiError({
    status,
    code: "unexpected_response",
    message: `The server answered with HTTP ${status} and no explanation.`,
    correlationId: headerCorrelation,
    retryAfterSeconds,
  });
}

/** A fetch that never reached the server (offline, proxy down, aborted). */
export function networkError(cause: unknown): ApiError {
  const aborted = cause instanceof DOMException && cause.name === "AbortError";
  return new ApiError({
    status: 0,
    code: "network_error",
    message: aborted
      ? "The request was cancelled."
      : "YouAgent could not be reached. Check that the app is running, then try again.",
  });
}

export interface FieldProblem {
  field: string;
  message: string;
}

/** The per-field problems of a `validation_error` (FastAPI/Pydantic `loc` + `msg`). */
export function fieldProblems(error: unknown): FieldProblem[] {
  if (!(error instanceof ApiError) || error.code !== "validation_error") return [];
  const details = error.details;
  const list = isRecord(details) && Array.isArray(details.errors) ? details.errors : details;
  if (!Array.isArray(list)) return [];
  const problems: FieldProblem[] = [];
  for (const item of list) {
    if (!isRecord(item)) continue;
    const loc = Array.isArray(item.loc) ? item.loc.map(String) : [];
    const field = loc.filter((part) => !["body", "query", "header", "path"].includes(part));
    problems.push({
      field: field.join(".") || "request",
      message: typeof item.msg === "string" ? item.msg : "Invalid value.",
    });
  }
  return problems;
}

export interface ErrorDescription {
  title: string;
  message: string;
  /** What the owner can do about it, when there is something to do. */
  action: string | null;
  correlationId: string | null;
}

/** Plain-language explanation of any error for an error state or a form alert. */
export function describeError(error: unknown): ErrorDescription {
  if (!(error instanceof ApiError)) {
    return {
      title: "Something went wrong",
      message: error instanceof Error ? error.message : "An unexpected error occurred.",
      action: "Try again. If it keeps happening, check the logs (make logs).",
      correlationId: null,
    };
  }
  const base = { message: error.message, correlationId: error.correlationId };
  switch (error.code) {
    case "unauthenticated":
      return { ...base, title: "Signed out", action: "Sign in again to continue." };
    case "forbidden":
      return { ...base, title: "Not allowed", action: "Reload the page and try again." };
    case "not_found":
      return { ...base, title: "Not found", action: null };
    case "validation_error": {
      const problems = fieldProblems(error);
      const message = problems.length
        ? problems.map((p) => `${p.field}: ${p.message}`).join("; ")
        : error.message;
      return { ...base, message, title: "Check the highlighted values", action: null };
    }
    case "stale_revision":
      return {
        ...base,
        title: "Changed elsewhere",
        action: "The latest version has been loaded. Review it and save again.",
      };
    case "rate_limited":
      return {
        ...base,
        title: "Too many attempts",
        action:
          error.retryAfterSeconds !== null
            ? `Wait ${formatWait(error.retryAfterSeconds)} before trying again.`
            : "Wait a few minutes before trying again.",
      };
    case "budget_exceeded":
      return {
        ...base,
        title: "Over budget",
        action: "Lower the request or raise the budget in channel setup.",
      };
    case "service_unavailable":
    case "network_error":
      return {
        ...base,
        title: "YouAgent is unavailable",
        action: "Check that the stack is running (make up), then try again.",
      };
    case "invalid_transition":
    case "conflict":
      return {
        ...base,
        title: "Not possible right now",
        action: "Refresh to see the latest state.",
      };
    case "provider_disabled":
      return { ...base, title: "Provider not available", action: "See Connections for details." };
    default:
      return {
        ...base,
        title: "Something went wrong",
        action: "Try again. If it keeps happening, check the logs (make logs).",
      };
  }
}

export function formatWait(seconds: number): string {
  if (seconds < 60) return `${seconds} second${seconds === 1 ? "" : "s"}`;
  const minutes = Math.ceil(seconds / 60);
  return `${minutes} minute${minutes === 1 ? "" : "s"}`;
}
