import { describe, expect, it } from "vitest";

import { formatMicroUsd, formatPaiseToInr, hasPermission, statusBadgeTone } from "./format";

describe("format helpers", () => {
  it("formats integer paise into Indian-grouped INR without float drift", () => {
    expect(formatPaiseToInr(0)).toBe("INR 0.00");
    expect(formatPaiseToInr(105)).toBe("INR 1.05");
    expect(formatPaiseToInr(5_000_000)).toBe("INR 50,000.00");
    expect(formatPaiseToInr(12_34_56_789)).toBe("INR 12,34,567.89");
    expect(formatPaiseToInr(-25_050)).toBe("-INR 250.50");
  });

  it("formats micro-USD and maps workflow tones and permissions", () => {
    expect(formatMicroUsd(0)).toBe("$0.0000");
    expect(formatMicroUsd(420_000)).toBe("$0.4200");
    expect(statusBadgeTone("READY_FOR_PAYMENT")).toBe("ok");
    expect(statusBadgeTone("BLOCKED_UNGROUNDED")).toBe("danger");
    expect(statusBadgeTone("VALIDATING")).toBe("warn");
    expect(statusBadgeTone("OTHER")).toBe("neutral");

    const me = {
      user_id: "u1",
      org_id: "o1",
      display_name: "Reviewer",
      roles: ["approver"],
      permissions: ["invoice.read", "invoice.guard"],
    };
    expect(hasPermission(me, "invoice.guard")).toBe(true);
    expect(hasPermission(me, "invoice.match")).toBe(false);
    expect(hasPermission(null, "invoice.read")).toBe(false);
  });
});
