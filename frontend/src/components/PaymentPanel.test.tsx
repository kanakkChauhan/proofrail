import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { PaymentPanel, type PaymentItemOut } from "./PaymentPanel";
import type { InvoiceDetail, MeResponse } from "../lib/types";

const PAYER: MeResponse = {
  user_id: "u-pay",
  org_id: "o-1",
  display_name: "Treasury User",
  roles: ["org_admin"],
  permissions: ["invoice.read", "payment.read", "payment.create", "payment.reconcile"],
};

const APPROVED_INV: InvoiceDetail = {
  id: "inv-pay-1111",
  status: "APPROVED",
  invoice_number_norm: "INV-2026-0099",
  fiscal_year: "2026-27",
  vendor_id: "v-1",
  source_document_id: "d-1",
  po_id: null,
  risk_tier: "AUTO",
  risk_reasons: [],
  extraction_status: "succeeded",
  extraction_error: null,
  cost_micro_usd: 0,
  issues: [],
  fields: [],
  version: {
    version_no: 1,
    invoice_date: "2026-12-23",
    due_date: "2027-01-22",
    currency: "INR",
    taxable_paise: 100_000,
    cgst_paise: 9_000,
    sgst_paise: 9_000,
    igst_paise: 0,
    grand_total_paise: 118_000,
    payee_ifsc: "HDFC0001234",
    has_payee_account: true,
  },
  lines: [],
};

const SAMPLE_PAYMENTS: PaymentItemOut[] = [
  {
    id: "p-1",
    invoice_id: "inv-pay-1111",
    amount_paise: 118_000,
    currency: "INR",
    ifsc: "HDFC0001234",
    idempotency_key: "pay-inv-pay-1",
    status: "CONFIRMED",
    evidence_epoch: 1,
    approval_id: "a-1",
    fact_version_id: "fv-1",
    erp_reference: "SIMERP-ABCDEF123456",
    failure_reason: null,
    sent_at: "2026-12-23T08:00:00Z",
    confirmed_at: "2026-12-23T08:00:01Z",
  },
];

describe("M9 PaymentPanel SSR rendering", () => {
  it("renders payment status, ERP reference, INR amount, and action controls", () => {
    const html = renderToStaticMarkup(
      <PaymentPanel
        me={PAYER}
        invoice={APPROVED_INV}
        payments={SAMPLE_PAYMENTS}
        busy={false}
        onCreatePayment={() => {}}
        onReconcile={() => {}}
      />,
    );
    expect(html).toContain("Payments &amp; Simulated ERP");
    expect(html).toContain("CONFIRMED");
    expect(html).toContain("SIMERP-ABCDEF123456");
    expect(html).toContain("INR 1,180.00");
    expect(html).toContain("Submit Payment");
    expect(html).toContain("Reconcile Stale Payments");
  });
});
