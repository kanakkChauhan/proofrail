import type { ApprovalItemOut } from "../components/ApprovalsPanel";
import type { PaymentItemOut } from "../components/PaymentPanel";
import type { BankChangeItemOut } from "../components/BankChangePanel";
import type { EvidencePackSummaryOut } from "../components/LedgerPanel";
import type {
  VendorContactOut,
  VendorDetailOut,
  VendorSummaryOut,
} from "../components/VendorMasterPanel";
import type {
  AgentProposalOut,
  ApiErrorPayload,
  AuditEventOut,
  GuardOut,
  InvestigationOut,
  InvoiceClaimsResponse,
  InvoiceDetail,
  InvoiceSummary,
  LoginResponse,
  MatchOut,
  MeResponse,
  OpsSummaryOut,
  PolicyCheckOut,
  PolicyCitationOut,
  PolicyDocumentOut,
} from "./types";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;

  constructor(status: number, code: string, message: string, requestId: string | null = null) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export interface ApiClientOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
}

export class ProofrailApiClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private csrfToken: string | null = null;

  constructor(options: ApiClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? "").replace(/\/$/, "");
    this.fetchImpl = options.fetchImpl ?? ((...args) => globalThis.fetch(...args));
  }

  setCsrfToken(token: string | null): void {
    this.csrfToken = token;
  }

  getCsrfToken(): string | null {
    return this.csrfToken;
  }

  private async request<T>(
    method: "GET" | "POST",
    path: string,
    body?: unknown,
  ): Promise<T> {
    const headers: Record<string, string> = {
      Accept: "application/json",
    };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (method !== "GET" && this.csrfToken) {
      headers["X-CSRF-Token"] = this.csrfToken;
    }

    const res = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      credentials: "include",
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });

    const requestId = res.headers.get("x-request-id");
    if (!res.ok) {
      let code = "HTTP_ERROR";
      let message = `Request failed with status ${res.status}`;
      try {
        const errBody = (await res.json()) as Partial<ApiErrorPayload>;
        if (typeof errBody.code === "string") {
          code = errBody.code;
        }
        if (typeof errBody.message === "string") {
          message = errBody.message;
        }
      } catch {
        // Non-JSON error response; keep status fallback.
      }
      throw new ApiClientError(res.status, code, message, requestId);
    }

    return (await res.json()) as T;
  }

  async login(orgSlug: string, email: string, password: string): Promise<LoginResponse> {
    const res = await this.request<LoginResponse>("POST", "/api/v1/auth/login", {
      org_slug: orgSlug,
      email,
      password,
    });
    this.csrfToken = res.csrf_token;
    return res;
  }

  async me(): Promise<MeResponse> {
    return this.request<MeResponse>("GET", "/api/v1/auth/me");
  }

  async logout(): Promise<void> {
    await this.request<{ status: string }>("POST", "/api/v1/auth/logout");
    this.csrfToken = null;
  }

  async listInvoices(limit = 50): Promise<InvoiceSummary[]> {
    return this.request<InvoiceSummary[]>("GET", `/api/v1/invoices?limit=${limit}`);
  }

  async getInvoice(invoiceId: string): Promise<InvoiceDetail> {
    return this.request<InvoiceDetail>("GET", `/api/v1/invoices/${invoiceId}`);
  }

  async getInvoiceClaims(invoiceId: string): Promise<InvoiceClaimsResponse> {
    return this.request<InvoiceClaimsResponse>("GET", `/api/v1/invoices/${invoiceId}/claims`);
  }

  async runGuard(invoiceId: string): Promise<GuardOut> {
    return this.request<GuardOut>("POST", `/api/v1/invoices/${invoiceId}/guard`);
  }

  async runMatch(invoiceId: string): Promise<MatchOut> {
    return this.request<MatchOut>("POST", `/api/v1/invoices/${invoiceId}/match`);
  }

  async runPolicyCheck(invoiceId: string): Promise<PolicyCheckOut> {
    return this.request<PolicyCheckOut>("POST", `/api/v1/invoices/${invoiceId}/policy-check`);
  }

  async listPolicies(): Promise<PolicyDocumentOut[]> {
    return this.request<PolicyDocumentOut[]>("GET", "/api/v1/policies");
  }

  async searchPolicies(query: string, limit = 5): Promise<PolicyCitationOut[]> {
    const encoded = encodeURIComponent(query);
    return this.request<PolicyCitationOut[]>(
      "GET",
      `/api/v1/policies/search?q=${encoded}&limit=${limit}`,
    );
  }

  async investigateInvoice(invoiceId: string): Promise<InvestigationOut> {
    return this.request<InvestigationOut>(
      "POST",
      `/api/v1/agent/invoices/${invoiceId}/investigate`,
      { max_steps: 6, budget_cap_micro_usd: 100_000 },
    );
  }

  async listProposals(invoiceId: string): Promise<AgentProposalOut[]> {
    return this.request<AgentProposalOut[]>(
      "GET",
      `/api/v1/agent/invoices/${invoiceId}/proposals`,
    );
  }

  async reviewProposal(
    proposalId: string,
    decision: "approve" | "reject",
    reviewNote?: string,
  ): Promise<AgentProposalOut> {
    return this.request<AgentProposalOut>(
      "POST",
      `/api/v1/agent/proposals/${proposalId}/review`,
      {
        decision,
        review_note: reviewNote?.trim() ? reviewNote.trim() : null,
      },
    );
  }

  async getOpsSummary(): Promise<OpsSummaryOut> {
    return this.request<OpsSummaryOut>("GET", "/api/v1/ops/summary");
  }

  async listApprovals(
    invoiceId?: string,
    limit = 50,
    subjectType?: "invoice" | "bank_change_request",
  ): Promise<ApprovalItemOut[]> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (invoiceId) params.set("invoice_id", invoiceId);
    if (subjectType) params.set("subject_type", subjectType);
    return this.request<ApprovalItemOut[]>("GET", `/api/v1/approvals?${params.toString()}`);
  }

  async requestApproval(invoiceId: string): Promise<ApprovalItemOut> {
    return this.request<ApprovalItemOut>("POST", `/api/v1/approvals/invoices/${invoiceId}/request`);
  }

  async decideApproval(
    approvalId: string,
    decision: "approve" | "reject",
    reason?: string,
  ): Promise<ApprovalItemOut> {
    return this.request<ApprovalItemOut>("POST", `/api/v1/approvals/${approvalId}/decide`, {
      decision,
      reason: reason?.trim() ? reason.trim() : null,
    });
  }

  async listPayments(invoiceId?: string, limit = 50): Promise<PaymentItemOut[]> {
    const query = invoiceId
      ? `?invoice_id=${encodeURIComponent(invoiceId)}&limit=${limit}`
      : `?limit=${limit}`;
    return this.request<PaymentItemOut[]>("GET", `/api/v1/payments${query}`);
  }

  async createPayment(
    invoiceId: string,
    amountPaise: number,
    idempotencyKey: string,
  ): Promise<PaymentItemOut> {
    return this.request<PaymentItemOut>("POST", "/api/v1/payments", {
      invoice_id: invoiceId,
      amount_paise: amountPaise,
      idempotency_key: idempotencyKey,
    });
  }

  async reconcilePayments(): Promise<{
    checked: number;
    confirmed: number;
    failed: number;
    still_pending: number;
  }> {
    return this.request("POST", "/api/v1/payments/reconcile");
  }

  async listBankChanges(vendorId?: string, limit = 50): Promise<BankChangeItemOut[]> {
    const query = vendorId
      ? `?vendor_id=${encodeURIComponent(vendorId)}&limit=${limit}`
      : `?limit=${limit}`;
    return this.request<BankChangeItemOut[]>("GET", `/api/v1/bank-changes${query}`);
  }

  async createBankChange(
    vendorId: string,
    accountNumber: string,
    ifsc: string,
  ): Promise<BankChangeItemOut> {
    return this.request<BankChangeItemOut>("POST", "/api/v1/bank-changes", {
      vendor_id: vendorId,
      account_number: accountNumber,
      ifsc,
    });
  }

  async confirmBankChangeVerification(
    sessionId: string,
    code: string,
  ): Promise<{ session_id: string; status: string }> {
    return this.request("POST", `/api/v1/bank-changes/verifications/${sessionId}/confirm`, {
      code,
    });
  }

  async applyBankChange(bcrId: string, approvalId: string): Promise<BankChangeItemOut> {
    return this.request<BankChangeItemOut>("POST", `/api/v1/bank-changes/${bcrId}/apply`, {
      approval_id: approvalId,
    });
  }

  async rejectBankChange(
    bcrId: string,
    targetState: "REJECTED" | "FRAUD_REVIEW" | "CANCELLED",
  ): Promise<BankChangeItemOut> {
    return this.request<BankChangeItemOut>("POST", `/api/v1/bank-changes/${bcrId}/reject`, {
      target_state: targetState,
    });
  }

  async listEvidencePacks(invoiceId?: string, limit = 20): Promise<EvidencePackSummaryOut[]> {
    const query = invoiceId
      ? `?invoice_id=${encodeURIComponent(invoiceId)}&limit=${limit}`
      : `?limit=${limit}`;
    return this.request<EvidencePackSummaryOut[]>("GET", `/api/v1/ledger/packs${query}`);
  }

  async sealEvidencePack(invoiceId: string): Promise<EvidencePackSummaryOut> {
    return this.request<EvidencePackSummaryOut>("POST", `/api/v1/ledger/invoices/${invoiceId}/seal`);
  }

  async verifyEvidencePack(packId: string): Promise<{
    pack_id: string;
    valid: boolean;
    stored_sha256_hex: string;
    computed_sha256_hex: string;
    reason: string | null;
  }> {
    return this.request("POST", `/api/v1/ledger/packs/${packId}/verify`);
  }

  async getVendor(vendorId: string): Promise<VendorDetailOut> {
    return this.request<VendorDetailOut>("GET", `/api/v1/vendors/${vendorId}`);
  }

  async updateVendorStatus(
    vendorId: string,
    status: "active" | "on_hold" | "blocked",
  ): Promise<VendorSummaryOut> {
    return this.request<VendorSummaryOut>("POST", `/api/v1/vendors/${vendorId}/status`, {
      status,
    });
  }

  async registerVendorContact(
    vendorId: string,
    kind: "phone" | "email",
    value: string,
    label?: string,
  ): Promise<VendorContactOut> {
    return this.request<VendorContactOut>("POST", `/api/v1/vendors/${vendorId}/contacts`, {
      kind,
      value,
      label: label?.trim() ? label.trim() : null,
      registered_via: "onboarding",
    });
  }

  async updateVendorContactStatus(
    vendorId: string,
    contactId: string,
    status: "active" | "frozen" | "superseded",
  ): Promise<VendorContactOut> {
    return this.request<VendorContactOut>(
      "POST",
      `/api/v1/vendors/${vendorId}/contacts/${contactId}/status`,
      { status },
    );
  }

  async listAuditEvents(subjectId?: string, limit = 25): Promise<AuditEventOut[]> {
    const query = subjectId
      ? `?subject_id=${encodeURIComponent(subjectId)}&limit=${limit}`
      : `?limit=${limit}`;
    return this.request<AuditEventOut[]>("GET", `/api/v1/ops/audit${query}`);
  }
}
