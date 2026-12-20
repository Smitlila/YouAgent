/**
 * The typed API client. Paths, parameters and bodies are checked against the generated
 * contract (`@youagent/contracts`), so a backend change that breaks the UI fails `tsc`.
 *
 * Every call goes to this app's same-origin `/api/v1` proxy. Mutations carry the CSRF token
 * from the `ya_csrf` cookie; failures become `ApiError`s with the API's error code.
 */
import type { Schemas, paths } from "@youagent/contracts";
import createClient, { type Middleware } from "openapi-fetch";

import { CSRF_HEADER, csrfToken } from "@/lib/csrf";
import { ApiError, networkError, toApiError } from "@/lib/errors";

type ApiResult<T> = { data?: T; error?: unknown; response: Response };

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export function csrfMiddleware(readToken: () => string | null = csrfToken): Middleware {
  return {
    onRequest({ request }) {
      if (SAFE_METHODS.has(request.method)) return request;
      const token = readToken();
      if (token) request.headers.set(CSRF_HEADER, token);
      return request;
    },
  };
}

/** Resolves to the data of a successful response, or throws an ApiError. */
export async function unwrap<T>(call: Promise<ApiResult<T>>): Promise<T> {
  let result: ApiResult<T>;
  try {
    result = await call;
  } catch (cause) {
    if (cause instanceof ApiError) throw cause;
    throw networkError(cause);
  }
  const { response } = result;
  if (!response.ok) throw toApiError(response.status, result.error, response.headers);
  return result.data as T;
}

/** The ETag revision `"r3"` → 3 (D-046), or null when the response has none. */
export function etagRevision(response: Response): number | null {
  const match = /^(?:W\/)?"?r?(\d{1,9})"?$/.exec(response.headers.get("etag") ?? "");
  return match ? Number.parseInt(match[1] ?? "", 10) : null;
}

export type RunStatusFilter = NonNullable<
  NonNullable<paths["/api/v1/runs"]["get"]["parameters"]["query"]>["status"]
>;

export interface ApiOptions {
  baseUrl?: string;
  fetch?: typeof fetch;
  readCsrfToken?: () => string | null;
}

export function createApi(options: ApiOptions = {}) {
  const client = createClient<paths>({
    baseUrl: options.baseUrl ?? "",
    fetch: options.fetch,
    credentials: "same-origin",
  });
  client.use(csrfMiddleware(options.readCsrfToken));
  const idem = (key: string) => ({ "Idempotency-Key": key });

  return {
    raw: client,

    // ------------------------------------------------------------------ auth
    login: (body: Schemas["LoginRequest"]) => unwrap(client.POST("/api/v1/auth/login", { body })),
    logout: () => unwrap(client.POST("/api/v1/auth/logout")),
    me: () => unwrap(client.GET("/api/v1/auth/me")),

    // ------------------------------------------------------- channels, profiles
    listChannels: () =>
      unwrap(client.GET("/api/v1/channels", { params: { query: { limit: 100 } } })),
    createChannel: (body: Schemas["ChannelCreate"], key: string) =>
      unwrap(client.POST("/api/v1/channels", { body, params: { header: idem(key) } })),
    patchChannel: (channelId: string, body: Schemas["ChannelPatch"]) =>
      unwrap(
        client.PATCH("/api/v1/channels/{channel_id}", {
          body,
          params: { path: { channel_id: channelId } },
        }),
      ),
    listProfiles: (channelId: string) =>
      unwrap(
        client.GET("/api/v1/profiles", { params: { query: { channel_id: channelId, limit: 1 } } }),
      ),
    createProfile: (body: Schemas["ProfileCreate"], key: string) =>
      unwrap(client.POST("/api/v1/profiles", { body, params: { header: idem(key) } })),
    patchProfile: (profileId: string, revision: number, body: Schemas["ProfilePatch"]) =>
      unwrap(
        client.PATCH("/api/v1/profiles/{profile_id}", {
          body,
          params: { path: { profile_id: profileId }, header: { "If-Match": `"r${revision}"` } },
        }),
      ),
    providers: () => unwrap(client.GET("/api/v1/providers")),
    budget: () => unwrap(client.GET("/api/v1/budget")),

    // ------------------------------------------------------- assistant, briefs
    parse: (body: Schemas["ParseIn"]) => unwrap(client.POST("/api/v1/assistant/parse", { body })),
    createBrief: (body: Schemas["BriefCreate"], key: string) =>
      unwrap(client.POST("/api/v1/briefs", { body, params: { header: idem(key) } })),

    // -------------------------------------------------------------------- runs
    listRuns: (query: { status?: RunStatusFilter; limit?: number; cursor?: string } = {}) =>
      unwrap(client.GET("/api/v1/runs", { params: { query: { limit: 50, ...query } } })),
    getRun: (runId: string) =>
      unwrap(client.GET("/api/v1/runs/{run_id}", { params: { path: { run_id: runId } } })),
    cancelRun: (runId: string, key: string) =>
      unwrap(
        client.POST("/api/v1/runs/{run_id}/cancel", {
          params: { path: { run_id: runId }, header: idem(key) },
        }),
      ),
    retryRun: (runId: string, key: string) =>
      unwrap(
        client.POST("/api/v1/runs/{run_id}/retry", {
          params: { path: { run_id: runId }, header: idem(key) },
        }),
      ),
    decideSpend: (runId: string, approve: boolean, key: string) =>
      unwrap(
        client.POST("/api/v1/runs/{run_id}/approve-spend", {
          body: { approve },
          params: { path: { run_id: runId }, header: idem(key) },
        }),
      ),
  };
}

export type Api = ReturnType<typeof createApi>;

/** The browser's client (same-origin proxy, CSRF from the cookie). */
export const api: Api = createApi();
