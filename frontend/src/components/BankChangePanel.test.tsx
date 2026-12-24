import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { BankChangePanel, type BankChangeItemOut } from "./BankChangePanel";
import type { InvoiceDetail, MeResponse } from "../lib/types";

const ADMIN: MeResponse = {
  user_id: "u-admin",
  org_id: "o-1",
  display_name: "Org Admin",
  roles: ["org_admin"],
  permissions: [
    "bank_change.read",
    "bank_change.create",
    "bank_change.verify",
    "bank_change.apply",
    "bank_change.reject",
  ],
};

const INV: InvoiceDetail = {
  id: "inv-bcr-1",
  status: "VALIDATING",
  invoice_number_norm: "INV-BCR-001",
  fiscal_year: "2026-27",
  vendor_id: "vendor-1111-2222",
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

const REQUESTS: BankChangeItemOut[] = [
  {
    id: "bcr-1",
    vendor_id: "vendor-1111-2222",
    state: "VERIFIED_CALLBACK",
    requested_last4: "5544",
    requested_ifsc: "ICIC0004321",
    verification_session_id: "vs-1",
    approval_id: null,
    applied_at: null,
  },
  {
    id: "bcr-2",
    vendor_id: "vendor-1111-2222",
    state: "VERIFYING",
    requested_last4: "7788",
    requested_ifsc: "HDFC0001234",
    verification_session_id: "vs-2",
    approval_id: null,
    applied_at: null,
  },
];

describe("M10 BankChangePanel SSR rendering", () => {
  it("renders verify-confirm, approval-picker apply, and reject controls", () => {
    const html = renderToStaticMarkup(
      <BankChangePanel
        me={ADMIN}
        invoice={INV}
        requests={REQUESTS}
        approvedBankChangeApprovals={[{ id: "appr-bcr-9999", status: "approved" }]}
        busy={false}
        onCreateRequest={() => {}}
        onConfirmVerification={() => {}}
        onApplyRequest={() => {}}
        onRejectRequest={() => {}}
      />,
    );
    expect(html).toContain("Confirm Verify");
    expect(html).toContain("Apply");
    expect(html).toContain("appr-bcr");
    expect(html).toContain("Reject");
  });
});
