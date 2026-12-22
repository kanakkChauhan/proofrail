export interface ApiErrorPayload {
  code: string;
  message: string;
  request_id?: string;
  details?: Record<string, unknown>;
}

export interface LoginResponse {
  csrf_token: string;
  expires_at: string;
  user: {
    id: string;
    display_name: string;
  };
}

export interface MeResponse {
  user_id: string;
  org_id: string;
  display_name: string;
  roles: string[];
  permissions: string[];
}

export interface InvoiceSummary {
  id: string;
  status: string;
  invoice_number_norm: string;
  fiscal_year: string;
  vendor_id: string | null;
  source_document_id: string;
}

export interface InvoiceLineOut {
  line_no: number;
  description: string;
  hsn_sac: string | null;
  qty: string;
  unit_price_paise: number;
  taxable_paise: number;
  tax_rate_bp: number;
}

export interface InvoiceVersionOut {
  version_no: number;
  invoice_date: string | null;
  due_date: string | null;
  currency: string;
  taxable_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  igst_paise: number;
  grand_total_paise: number;
  payee_ifsc: string | null;
  has_payee_account: boolean;
}

export interface InvoiceDetail extends InvoiceSummary {
  po_id: string | null;
  risk_tier: string | null;
  risk_reasons: string[];
  extraction_status: string | null;
  extraction_error: string | null;
  cost_micro_usd: number | null;
  issues: Record<string, unknown>[];
  fields: Record<string, unknown>[];
  version: InvoiceVersionOut | null;
  lines: InvoiceLineOut[];
}

export interface ClaimOut {
  claim_id: string;
  evidence_id: string;
  field: string;
  line_no: number | null;
  value_raw: string;
  anchor_status: string;
  status: string;
  evidence_epoch: number;
  page_no: number | null;
  box: number[] | null;
  policy_chunk_id: string | null;
  raw_text: string;
}

export interface InvoiceClaimsResponse {
  invoice_id: string;
  evidence_epoch: number;
  claims: ClaimOut[];
}

export interface GuardOut {
  invoice_id: string;
  verdict: string;
  reasons: string[];
  from_status: string;
  to_status: string;
  audited: boolean;
}

export interface MatchOut {
  invoice_id: string;
  from_status: string;
  to_status: string;
  issue_codes: string[];
  mapped_lines: Record<string, number>;
  audited: boolean;
}

export interface PolicyDocumentOut {
  id: string;
  code: string;
  title: string;
  version_no: number;
  status: string;
  rules_json: Record<string, unknown>;
  chunk_count?: number | null;
  created?: boolean | null;
}

export interface PolicyCitationOut {
  chunk_id: string;
  policy_document_id: string;
  code: string;
  title: string;
  version_no: number;
  chunk_no: number;
  section_heading: string;
  citation_ref: string;
  snippet: string;
  score: number;
}

export interface PolicyCheckOut {
  invoice_id: string;
  evidence_epoch: number;
  grand_total_paise: number;
  required_role: string;
  min_approvals: number;
  citation_ref: string | null;
  citations: string[];
  claim_ids: string[];
  audited: boolean;
}

export interface InvestigationOut {
  run_id: string;
  invoice_id: string;
  evidence_epoch: number;
  model_id: string;
  status: string;
  step_count: number;
  input_tokens: number;
  output_tokens: number;
  cost_micro_usd: number;
  error_code: string | null;
  final_summary: string | null;
  proposal_id: string | null;
  proposal_type: string | null;
  proposal_status: string | null;
  guard_status: string | null;
  cited_claim_ids: string[];
  cited_policy_refs: string[];
}

export interface AgentProposalOut {
  id: string;
  agent_run_id: string;
  invoice_id: string;
  evidence_epoch: number;
  proposal_type: string;
  summary: string;
  rationale: string;
  cited_claim_ids: string[];
  cited_policy_refs: string[];
  guard_status: string;
  status: string;
  reviewed_by: string | null;
  review_note: string | null;
}

export interface HttpMetricsOut {
  total_requests: number;
  error_5xx_count: number;
  by_status_class: Record<string, number>;
  avg_latency_ms: number;
  p95_latency_ms: number;
  max_latency_ms: number;
}

export interface OpsSummaryOut {
  org_id: string;
  invoices_by_status: Record<string, intNumber>;
  agent_runs_by_status: Record<string, intNumber>;
  agent_proposals_by_status: Record<string, intNumber>;
  active_policy_count: number;
  total_ai_cost_micro_usd: number;
  audit_event_count: number;
  audit_chain_valid: boolean;
  http_metrics: HttpMetricsOut;
}

type intNumber = number;

export interface AuditEventOut {
  seq: number;
  event_type: string;
  actor_ref: string;
  subject_type: string;
  subject_id: string | null;
  payload: Record<string, unknown>;
  request_id: string;
  created_at: string;
}
