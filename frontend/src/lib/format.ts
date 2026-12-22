import type { MeResponse } from "./types";

export type BadgeTone = "ok" | "warn" | "danger" | "neutral";

function formatIndianInteger(digits: string): string {
  if (digits.length <= 3) {
    return digits;
  }
  const lastThree = digits.slice(-3);
  const rest = digits.slice(0, -3);
  const groupedRest = rest.replace(/\B(?=(\d{2})+(?!\d))/g, ",");
  return `${groupedRest},${lastThree}`;
}

/** Exact integer-paise formatter (zero floating-point arithmetic). */
export function formatPaiseToInr(paise: number): string {
  const safe = Math.trunc(paise);
  const negative = safe < 0;
  const absVal = Math.abs(safe);
  const rupees = Math.floor(absVal / 100);
  const rem = absVal % 100;
  const rupeeStr = formatIndianInteger(String(rupees));
  const paiseStr = String(rem).padStart(2, "0");
  return `${negative ? "-" : ""}INR ${rupeeStr}.${paiseStr}`;
}

/** Format integer micro-USD (1 USD = 1_000_000 micro-USD) to 4 decimal places. */
export function formatMicroUsd(microUsd: number): string {
  const safe = Math.max(0, Math.trunc(microUsd));
  const dollars = Math.floor(safe / 1_000_000);
  const frac = Math.floor((safe % 1_000_000) / 100);
  return `$${dollars}.${String(frac).padStart(4, "0")}`;
}

export function statusBadgeTone(status: string): BadgeTone {
  const norm = status.toUpperCase();
  if (
    norm === "READY_FOR_PAYMENT" ||
    norm === "PAID" ||
    norm === "ANCHORED" ||
    norm === "VERIFIED_GROUNDED" ||
    norm === "APPROVED" ||
    norm === "ADVANCE" ||
    norm === "AUTO"
  ) {
    return "ok";
  }
  if (
    norm === "EXCEPTION" ||
    norm === "BLOCKED_UNGROUNDED" ||
    norm === "BLOCKED_POLICY_MISSING" ||
    norm === "UNANCHORED" ||
    norm === "REJECTED" ||
    norm === "BLOCK" ||
    norm === "HIGH"
  ) {
    return "danger";
  }
  if (
    norm === "VALIDATING" ||
    norm === "PENDING_APPROVAL" ||
    norm === "PROPOSED" ||
    norm === "AMBIGUOUS" ||
    norm === "REVIEW" ||
    norm === "HOLD"
  ) {
    return "warn";
  }
  return "neutral";
}

export function hasPermission(me: MeResponse | null, permission: string): boolean {
  if (!me) {
    return false;
  }
  return me.permissions.includes(permission);
}

export function sumCounts(counts: Record<string, number>): number {
  return Object.values(counts).reduce((acc, n) => acc + n, 0);
}
