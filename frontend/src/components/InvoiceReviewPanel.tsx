import { useState } from "react";
import type { FormEvent, ReactElement } from "react";

import { formatMicroUsd, formatPaiseToInr, hasPermission, statusBadgeTone } from "../lib/format";
import type {
  AgentProposalOut,
  AuditEventOut,
  InvoiceClaimsResponse,
  InvoiceDetail,
  MeResponse,
  PolicyCitationOut,
  PolicyDocumentOut,
} from "../lib/types";

export type ReviewTab = "evidence" | "proposals" | "policies" | "audit";

export interface InvoiceReviewPanelProps {
  me: MeResponse;
  invoice: InvoiceDetail | null;
  claims: InvoiceClaimsResponse | null;
  proposals: AgentProposalOut[];
  policies: PolicyDocumentOut[];
  policyHits: PolicyCitationOut[];
  auditEvents: AuditEventOut[];
  busyAction: string | null;
  feedbackMessage: string | null;
  errorMessage: string | null;
  onRunPolicyCheck: () => void;
  onRunGuard: () => void;
  onRunMatch: () => void;
  onRunAgent: () => void;
  onReviewProposal: (proposalId: string, decision: "approve" | "reject", note: string) => void;
  onSearchPolicies: (query: string) => void;
}

export function InvoiceReviewPanel({
  me,
  invoice,
  claims,
  proposals,
  policies,
  policyHits,
  auditEvents,
  busyAction,
  feedbackMessage,
  errorMessage,
  onRunPolicyCheck,
  onRunGuard,
  onRunMatch,
  onRunAgent,
  onReviewProposal,
  onSearchPolicies,
}: InvoiceReviewPanelProps): ReactElement {
  const [tab, setTab] = useState<ReviewTab>("evidence");
  const [policyQuery, setPolicyQuery] = useState("approval limit invoice threshold");
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});

  if (!invoice) {
    return (
      <section className="pr-card" aria-label="Invoice detail">
        <h2 style={{ marginTop: 0 }}>Select an invoice</h2>
        <p className="pr-muted">
          Choose an invoice from the queue to inspect anchored evidence, policy citations, agent
          proposals, and audit history.
        </p>
      </section>
    );
  }

  function handlePolicySearch(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (policyQuery.trim()) {
      onSearchPolicies(policyQuery.trim());
    }
  }

  return (
    <section className="pr-card" aria-label="Invoice review workbench">
      <div className="pr-row">
        <div>
          <h2 style={{ margin: 0 }}>{invoice.invoice_number_norm}</h2>
          <div className="pr-muted">
            FY {invoice.fiscal_year} · Epoch {claims ? claims.evidence_epoch : "-"} ·{" "}
            <span className="pr-mono">{invoice.id}</span>
          </div>
        </div>
        <div className="pr-row">
          <span className={`pr-badge pr-badge-${statusBadgeTone(invoice.status)}`}>
            {invoice.status}
          </span>
          {invoice.risk_tier ? (
            <span className={`pr-badge pr-badge-${statusBadgeTone(invoice.risk_tier)}`}>
              RISK: {invoice.risk_tier}
            </span>
          ) : null}
        </div>
      </div>

      {invoice.version ? (
        <div className="pr-metrics-strip" style={{ marginTop: 12 }}>
          <div className="pr-metric">
            <span className="pr-muted">Grand Total</span>
            <strong>{formatPaiseToInr(invoice.version.grand_total_paise)}</strong>
          </div>
          <div className="pr-metric">
            <span className="pr-muted">Taxable</span>
            <strong>{formatPaiseToInr(invoice.version.taxable_paise)}</strong>
          </div>
          <div className="pr-metric">
            <span className="pr-muted">GST (C/S/I)</span>
            <strong>
              {formatPaiseToInr(
                invoice.version.cgst_paise +
                  invoice.version.sgst_paise +
                  invoice.version.igst_paise,
              )}
            </strong>
          </div>
          <div className="pr-metric">
            <span className="pr-muted">Payee IFSC</span>
            <strong>{invoice.version.payee_ifsc ?? "Not set"}</strong>
          </div>
          <div className="pr-metric">
            <span className="pr-muted">Extraction Cost</span>
            <strong>
              {invoice.cost_micro_usd !== null ? formatMicroUsd(invoice.cost_micro_usd) : "-"}
            </strong>
          </div>
        </div>
      ) : null}

      <div className="pr-row" style={{ marginTop: 14, justifyContent: "flex-start" }}>
        <button
          type="button"
          className="pr-btn"
          disabled={busyAction !== null || !hasPermission(me, "policy.evaluate")}
          onClick={onRunPolicyCheck}
        >
          {busyAction === "policy" ? "Checking policy..." : "Run Policy Check"}
        </button>
        <button
          type="button"
          className="pr-btn"
          disabled={busyAction !== null || !hasPermission(me, "invoice.guard")}
          onClick={onRunGuard}
        >
          {busyAction === "guard" ? "Running guard..." : "Run Guard"}
        </button>
        <button
          type="button"
          className="pr-btn pr-btn-primary"
          disabled={busyAction !== null || !hasPermission(me, "invoice.match")}
          onClick={onRunMatch}
        >
          {busyAction === "match" ? "Matching..." : "Run 3-Way Match"}
        </button>
        <button
          type="button"
          className="pr-btn"
          disabled={busyAction !== null || !hasPermission(me, "agent.run")}
          onClick={onRunAgent}
        >
          {busyAction === "agent" ? "Investigating..." : "Run Offline Agent"}
        </button>
      </div>

      {feedbackMessage ? (
        <div className="pr-banner pr-banner-info" role="status" style={{ marginTop: 12 }}>
          {feedbackMessage}
        </div>
      ) : null}
      {errorMessage ? (
        <div className="pr-banner pr-banner-error" role="alert" style={{ marginTop: 12 }}>
          {errorMessage}
        </div>
      ) : null}

      <div className="pr-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "evidence"}
          className="pr-btn pr-tab"
          onClick={() => setTab("evidence")}
        >
          Evidence & Claims ({claims ? claims.claims.length : 0})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "proposals"}
          className="pr-btn pr-tab"
          onClick={() => setTab("proposals")}
        >
          Agent Proposals ({proposals.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "policies"}
          className="pr-btn pr-tab"
          onClick={() => setTab("policies")}
        >
          Policies ({policies.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "audit"}
          className="pr-btn pr-tab"
          onClick={() => setTab("audit")}
        >
          Audit Trail ({auditEvents.length})
        </button>
      </div>

      {tab === "evidence" ? (
        <div>
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Anchored Claims & Provenance</h3>
          {claims && claims.claims.length > 0 ? (
            <table className="pr-table">
              <thead>
                <tr>
                  <th>Field</th>
                  <th>Value</th>
                  <th>Anchor</th>
                  <th>Source</th>
                  <th>Epoch</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {claims.claims.map((c) => (
                  <tr key={c.claim_id}>
                    <td className="pr-mono">{c.field}</td>
                    <td>{c.value_raw}</td>
                    <td>
                      <span className={`pr-badge pr-badge-${statusBadgeTone(c.anchor_status)}`}>
                        {c.anchor_status}
                      </span>
                    </td>
                    <td className="pr-muted">
                      {c.policy_chunk_id
                        ? `policy:${c.policy_chunk_id.slice(0, 8)}`
                        : c.page_no !== null
                          ? `page ${c.page_no}`
                          : "none"}
                    </td>
                    <td>{c.evidence_epoch}</td>
                    <td>{c.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="pr-muted">No claims recorded for this invoice yet.</p>
          )}

          <h3 style={{ marginTop: 18, fontSize: 15 }}>Invoice Lines</h3>
          {invoice.lines.length > 0 ? (
            <table className="pr-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Description</th>
                  <th>Qty</th>
                  <th>Unit Price</th>
                  <th>Taxable</th>
                </tr>
              </thead>
              <tbody>
                {invoice.lines.map((line) => (
                  <tr key={line.line_no}>
                    <td>{line.line_no}</td>
                    <td>{line.description}</td>
                    <td>{line.qty}</td>
                    <td>{formatPaiseToInr(line.unit_price_paise)}</td>
                    <td>{formatPaiseToInr(line.taxable_paise)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="pr-muted">No line items extracted.</p>
          )}
        </div>
      ) : null}

      {tab === "proposals" ? (
        <div>
          {proposals.length === 0 ? (
            <p className="pr-muted">No agent proposals yet. Run Offline Agent to investigate.</p>
          ) : (
            proposals.map((prop) => {
              const noteVal = reviewNotes[prop.id] ?? "";
              const canReview =
                prop.status === "proposed" &&
                hasPermission(me, "agent.review") &&
                busyAction === null;
              return (
                <article key={prop.id} className="pr-proposal">
                  <div className="pr-row">
                    <strong>{prop.proposal_type}</strong>
                    <div className="pr-row">
                      <span className={`pr-badge pr-badge-${statusBadgeTone(prop.guard_status)}`}>
                        {prop.guard_status}
                      </span>
                      <span className={`pr-badge pr-badge-${statusBadgeTone(prop.status)}`}>
                        {prop.status}
                      </span>
                    </div>
                  </div>
                  <p style={{ margin: "8px 0 4px" }}>{prop.summary}</p>
                  <p className="pr-muted" style={{ margin: "0 0 8px" }}>
                    {prop.rationale}
                  </p>
                  <div className="pr-muted">
                    Claims cited: {prop.cited_claim_ids.length} · Policy refs:{" "}
                    {prop.cited_policy_refs.join(", ") || "none"} · Epoch {prop.evidence_epoch}
                  </div>
                  {prop.review_note ? (
                    <div className="pr-muted" style={{ marginTop: 6 }}>
                      Review note: {prop.review_note}
                    </div>
                  ) : null}
                  {prop.status === "proposed" ? (
                    <div className="pr-row" style={{ marginTop: 10 }}>
                      <input
                        className="pr-input"
                        style={{ flex: 1 }}
                        type="text"
                        placeholder="Optional human review note..."
                        value={noteVal}
                        onChange={(e) =>
                          setReviewNotes((prev) => ({ ...prev, [prop.id]: e.target.value }))
                        }
                      />
                      <button
                        type="button"
                        className="pr-btn pr-btn-primary"
                        disabled={!canReview}
                        onClick={() => onReviewProposal(prop.id, "approve", noteVal)}
                      >
                        Approve
                      </button>
                      <button
                        type="button"
                        className="pr-btn pr-btn-danger"
                        disabled={!canReview}
                        onClick={() => onReviewProposal(prop.id, "reject", noteVal)}
                      >
                        Reject
                      </button>
                    </div>
                  ) : null}
                </article>
              );
            })
          )}
        </div>
      ) : null}

      {tab === "policies" ? (
        <div>
          <form onSubmit={handlePolicySearch} className="pr-row" style={{ marginBottom: 12 }}>
            <input
              className="pr-input"
              style={{ flex: 1 }}
              type="search"
              value={policyQuery}
              onChange={(e) => setPolicyQuery(e.target.value)}
              placeholder="Search active approval policies (FTS + trigram)..."
            />
            <button
              type="submit"
              className="pr-btn pr-btn-primary"
              disabled={!hasPermission(me, "policy.read") || busyAction !== null}
            >
              Search Policies
            </button>
          </form>

          {policyHits.length > 0 ? (
            <div style={{ marginBottom: 14 }}>
              <h3 style={{ fontSize: 14, marginTop: 0 }}>Search Citations</h3>
              {policyHits.map((hit) => (
                <div key={hit.chunk_id} className="pr-proposal">
                  <div className="pr-row">
                    <strong>{hit.citation_ref}</strong>
                    <span className="pr-muted">score {hit.score.toFixed(3)}</span>
                  </div>
                  <p style={{ margin: "6px 0 0", fontSize: 13 }}>{hit.snippet}</p>
                </div>
              ))}
            </div>
          ) : null}

          <h3 style={{ fontSize: 14, marginTop: 0 }}>Active Policy Documents</h3>
          {policies.length === 0 ? (
            <p className="pr-muted">No active policies published.</p>
          ) : (
            <table className="pr-table">
              <thead>
                <tr>
                  <th>Code</th>
                  <th>Title</th>
                  <th>Version</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {policies.map((pol) => (
                  <tr key={pol.id}>
                    <td className="pr-mono">{pol.code}</td>
                    <td>{pol.title}</td>
                    <td>v{pol.version_no}</td>
                    <td>{pol.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      ) : null}

      {tab === "audit" ? (
        <div>
          {auditEvents.length === 0 ? (
            <p className="pr-muted">No audit events for this invoice yet.</p>
          ) : (
            <table className="pr-table">
              <thead>
                <tr>
                  <th>Seq</th>
                  <th>Event</th>
                  <th>Actor</th>
                  <th>Request ID</th>
                  <th>Timestamp</th>
                </tr>
              </thead>
              <tbody>
                {auditEvents.map((ev) => (
                  <tr key={ev.seq}>
                    <td>{ev.seq}</td>
                    <td className="pr-mono">{ev.event_type}</td>
                    <td className="pr-muted">{ev.actor_ref}</td>
                    <td className="pr-mono">{ev.request_id}</td>
                    <td className="pr-muted">{ev.created_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      ) : null}
    </section>
  );
}
