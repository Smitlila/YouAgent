import { execFileSync } from "node:child_process";
import path from "node:path";

const ROOT = path.resolve(import.meta.dirname, "../../..");

export function credentials(): { email: string; password: string } {
  const email = process.env.E2E_EMAIL;
  const password = process.env.E2E_PASSWORD;
  if (!email || !password) {
    throw new Error("E2E_EMAIL and E2E_PASSWORD are not set: run the suite with `make test-e2e`.");
  }
  return { email, password };
}

/**
 * Empties the throwaway database (all content, sessions included; the owner account stays)
 * and deletes the stored media, after waiting for running work to finish.
 */
export function resetStack(): void {
  const db = process.env.E2E_DB;
  if (!db || !db.endsWith("_e2e"))
    throw new Error("E2E_DB must name the throwaway *_e2e database.");
  execFileSync("uv", ["run", "python", "tests/e2e/support/e2e_db.py", "reset"], {
    cwd: ROOT,
    env: { ...process.env, POSTGRES_DB: db, PYTHONPATH: `${ROOT}:${ROOT}/apps/api` },
    stdio: "inherit",
    timeout: 240_000,
  });
}

export const OUTPUT_DIR = path.join(ROOT, "tests/e2e/.output");
