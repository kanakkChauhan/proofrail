import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { InvoiceQueue } from "./InvoiceQueue";
import { InvoiceReviewPanel } from "./InvoiceReviewPanel";
import { LoginPanel } from "./LoginPanel";
import { OpsBar } from "./OpsBar";
import type {
  AgentProposalOut,
  InvoiceClaimsResponse,
  InvoiceDetail,
  MeResponse,
  OpsSummaryOut,
} from "../lib/types";

const SAMPLE_ME: MeResponse = {
  user_id: "u-1",
  org_id: "o-1",
  display_name: "Priya Controller",
  roles: ["controller"],
  permissions: [
    "invoice.read",
    "invoice.guard",
    "invoice.match",
    "policy.read",
    "policy.evaluate",
    "agent.read",
    "agent.run",
    "agent.review",
  ],
};

const SAMPLE_OPS: OpsSummaryOut = {
  org_id: "o-1",
  invoices_by_status: { VALIDATING: 2, READY_FOR_PAYMENT: 1 },
  agent_runs_by_status: { completed: 2 },
  agent_proposals_by_status: { proposed: 1 },
  active_policy_count: 1,
  total_ai_cost_micro_usd: 1500,
  audit_event_count: 7,
  audit_chain_valid: true,
  http_metrics: {
    total_requests: 12,
    error_5xx_count: 0,
    by_status_class: { "2xx": 12 },
    avg_latency_ms: 4.5,
    p95_latency_ms: 9.2,
    max_latency_ms: 11.0,
  },
};

const SAMPLE_INVOICE: InvoiceDetail = {
  id: "inv-1111-2222",
  status: "VALIDATING",
  invoice_number_norm: "INV-2026-0042",
  fiscal_year: "2026-27",
  vendor_id: "v-1",
  source_document_id: "d-1",
  po_id: "po-1",
  risk_tier: "AUTO",
  risk_reasons: [],
  extraction_status: "succeeded",
  extraction_error: null,
  cost_micro_usd: 420,
  issues: [],
  fields: [],
  version: {
    version_no: 1,
    invoice_date: "2026-12-20",
    due_date: "2027-01-19",
    currency: "INR",
    taxable_paise: 100_000,
    cgst_paise: 9_000,
    sgst_paise: 9_000,
    igst_paise: 0,
    grand_total_paise: 118_000,
    payee_ifsc: "HDFC0000001",
    has_payee_account: true,
  },
  lines: [
    {
      line_no: 1,
      description: "Cloud compute",
      hsn_sac: "998315",
      qty: "1.000",
      unit_price_paise: 100_000,
      taxable_paise: 100_000,
      tax_rate_bp: 1800,
    },
  ],
};

const SAMPLE_CLAIMS: InvoiceClaimsResponse = {
  invoice_id: "inv-1111-2222",
  evidence_epoch: 2,
  claims: [
    {
      claim_id: "c-1",
      evidence_id: "e-1",
      field: "grand_total",
      line_no: null,
      value_raw: "1180.00",
      anchor_status: "anchored",
      status: "valid",
      evidence_epoch: 2,
      page_no: 1,
      box: [0.1, 0.2, 0.3, 0.4],
      policy_chunk_id: null,
      raw_text: "INR 1,180.00",
    },
  ],
};

const SAMPLE_PROPOSALS: AgentProposalOut[] = [
  {
    id: "p-1",
    agent_run_id: "r-1",
    invoice_id: "inv-1111-2222",
    evidence_epoch: 2,
    proposal_type: "request_human_review",
    summary: "Evidence verified; ready for human sign-off.",
    rationale: "Anchored total matches PO and policy.",
    cited_claim_ids: ["c-1"],
    cited_policy_refs: ["AP-LIMITS v1 §1"],
    guard_status: "verified_grounded",
    status: "proposed",
    reviewed_by: null,
    review_note: null,
  },
];

describe("M8 Review Workbench SSR rendering", () => {
  it("renders LoginPanel, OpsBar, InvoiceQueue, and InvoiceReviewPanel cleanly", () => {
    const loginHtml = renderToStaticMarkup(
      <LoginPanel onLogin={async () => {}} errorMessage={null} busy={false} />,
    );
    expect(loginHtml).toContain("Proofrail Control Console");

    const opsHtml = renderToStaticMarkup(
      <OpsBar
        me={SAMPLE_ME}
        ops={SAMPLE_OPS}
        refreshing={false}
        onRefresh={() => {}}
        onLogout={() => {}}
      />,
    );
    expect(opsHtml).toContain("VALID (7)");
    expect(opsHtml).toContain("9.2 ms");

    const queueHtml = renderToStaticMarkup(
      <InvoiceQueue
        invoices={[SAMPLE_INVOICE]}
        selectedId={SAMPLE_INVOICE.id}
        statusFilter="ALL"
        searchText=""
        onStatusFilterChange={() => {}}
        onSearchTextChange={() => {}}
        onSelect={() => {}}
      />,
    );
    expect(queueHtml).toContain("INV-2026-0042");

    const reviewHtml = renderToStaticMarkup(
      <InvoiceReviewPanel
        me={SAMPLE_ME}
        invoice={SAMPLE_INVOICE}
        claims={SAMPLE_CLAIMS}
        proposals={SAMPLE_PROPOSALS}
        policies={[]}
        policyHits={[]}
        auditEvents={[]}
        busyAction={null}
        feedbackMessage={null}
        errorMessage={null}
        onRunPolicyCheck={() => {}}
        onRunGuard={() => {}}
        onRunMatch={() => {}}
        onRunAgent={() => {}}
        onReviewProposal={() => {}}
        onSearchPolicies={() => {}}
      />,
    );
    expect(reviewHtml).toContain("INR 1,180.00");
    expect(reviewHtml).toContain("Run 3-Way Match");
    expect(reviewHtml).toContain("Agent Proposals (1)");
  });
});
