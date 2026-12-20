/**
 * Idempotency keys for POSTs that create things (D-046): 1–128 characters of
 * `A–Z a–z 0–9 . _ : -`. One key per user intent (for example one brief preview), so a
 * double click or a retried request replays the first response instead of acting twice.
 */
const ALLOWED = /^[A-Za-z0-9._:-]{1,128}$/;

export function newIdempotencyKey(purpose: string): string {
  const key = `${purpose}:${crypto.randomUUID()}`;
  if (!ALLOWED.test(key)) throw new Error(`Invalid idempotency key purpose: ${purpose}`);
  return key;
}

export function isValidIdempotencyKey(key: string): boolean {
  return ALLOWED.test(key);
}
