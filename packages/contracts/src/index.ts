/**
 * The YouAgent API contract, generated from the backend's OpenAPI document.
 *
 * Regenerate with `make contracts` after changing an API route or schema. The drift check in
 * `make lint` (and CI) fails when `openapi.json` or `schema.d.ts` is stale.
 */
import type { components, operations, paths } from "./schema";

export type { components, operations, paths };

/** Every named schema of the API (request and response bodies). */
export type Schemas = components["schemas"];

/** The API's error envelope: `{"error": {code, message, details, correlation_id}}`. */
export type ErrorResponse = Schemas["ErrorResponse"];
