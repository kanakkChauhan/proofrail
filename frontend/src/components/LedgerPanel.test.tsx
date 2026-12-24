import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { LedgerPanel, type EvidencePackSummaryOut } from "./LedgerPanel";
import type { InvoiceDetail, MeResponse } from "../lib/types";

const ADMIN: MeResponse = {
  user_id: "u-admin",
  org_id: "o-1",
  display_name: "Org Admin",
  roles: ["org_admin"],
  permissions: ["ledger.read", "ledger.export"],
};

const INV: InvoiceDetail = {
  id: "inv-led-1",
  status: "PAID_VERIFIED",
  invoice_number_norm: "INV-LED-001",
  fiscal_year: "2026-27",
  vendor_id: "vendor-1111",
  source_document_id: "doc-1",
  po_id: null,
  risk_tier: "AUTO",
  risk_reasons: [],
  extraction_status: "succeeded",
  extraction_error: null,
  cost_micro_usd: 0,
  issues: [],
  fields: [],
  version: null,
  lines: [],
};

const PACKS: EvidencePackSummaryOut[] = [
  {
    id: "pack-1",
    invoice_id: "inv-led-1",
    evidence_epoch: 2,
    pack_version: "v1",
    pack_sha256_hex: "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    audit_chain_valid: true,
    created_at: "2026-12-24T11:00:00Z",
  },
];

describe("M11 LedgerPanel SSR rendering", () => {
  it("renders sealed evidence pack fingerprint, audit status, and controls", () => {
    const html = renderToStaticMarkup(
      <LedgerPanel
        me={ADMIN}
        invoice={INV}
        packs={PACKS}
        busy={false}
        onSealPack={() => {}}
        onVerifyPack={() => {}}
      />,
    );
    expect(html).toContain("Provenance Ledger");
    expect(html).toContain("Seal Evidence Pack");
    expect(html).toContain("abcdef0123456789");
    expect(html).toContain("CHAIN_OK");
    expect(html).toContain("Verify Hash");
  });
});
