/**
 * Money is an integer number of micro-USD everywhere (1 USD = 1,000,000). These helpers never
 * use floating point for amounts: parsing works on the decimal string.
 */

export const MICRO_PER_USD = 1_000_000;

/** "$12.50"; amounts under a cent keep up to four decimals ("$0.0035"). */
export function formatUsd(micro: number | null | undefined): string {
  if (micro === null || micro === undefined || !Number.isFinite(micro)) return "—";
  const negative = micro < 0;
  const abs = Math.abs(Math.trunc(micro));
  const dollars = Math.floor(abs / MICRO_PER_USD);
  const fraction = abs % MICRO_PER_USD;
  let decimals = fraction.toString().padStart(6, "0");
  if (dollars === 0 && fraction > 0 && fraction < 10_000) {
    decimals = decimals.slice(0, 4).replace(/0+$/, "").padEnd(2, "0");
    if (decimals === "00") decimals = "0001"; // never show a non-zero amount as $0.00
  } else {
    decimals = decimals.slice(0, 2);
  }
  const grouped = dollars.toLocaleString("en-US");
  return `${negative ? "-" : ""}$${grouped}.${decimals}`;
}

export type ParseResult = { ok: true; micro: number } | { ok: false; error: string };

/**
 * Parses an owner-typed dollar amount ("5", "5.25", "$1,200.5") into micro-USD.
 * Rejects negatives, more than six decimals and anything above `maxMicro`.
 */
export function parseUsd(input: string, maxMicro = 10_000_000_000): ParseResult {
  const cleaned = input.trim().replace(/^\$/, "").replaceAll(",", "");
  if (cleaned === "") return { ok: false, error: "Enter an amount." };
  const match = /^(\d{1,7})(?:\.(\d{0,6}))?$/.exec(cleaned);
  if (!match) {
    return /^-/.test(cleaned)
      ? { ok: false, error: "The amount cannot be negative." }
      : { ok: false, error: "Enter an amount like 5 or 5.25." };
  }
  const whole = Number.parseInt(match[1] ?? "0", 10);
  const fraction = Number.parseInt((match[2] ?? "").padEnd(6, "0"), 10);
  const micro = whole * MICRO_PER_USD + fraction;
  if (micro > maxMicro) return { ok: false, error: `The most allowed is ${formatUsd(maxMicro)}.` };
  return { ok: true, micro };
}

/** A plain editable string for an amount ("5", "5.25"), the inverse of parseUsd. */
export function microToInput(micro: number | null | undefined): string {
  if (micro === null || micro === undefined) return "";
  const dollars = Math.floor(micro / MICRO_PER_USD);
  const fraction = (micro % MICRO_PER_USD).toString().padStart(6, "0").replace(/0+$/, "");
  return fraction ? `${dollars}.${fraction}` : String(dollars);
}
