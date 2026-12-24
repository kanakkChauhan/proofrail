import { useState } from "react";
import type { ReactElement } from "react";

import { hasPermission, statusBadgeTone } from "../lib/format";
import type { InvoiceDetail, MeResponse } from "../lib/types";

export interface BankChangeItemOut {
  id: string;
  vendor_id: string;
  state: string;
  requested_last4: string;
  requested_ifsc: string;
  verification_session_id: string | null;
  approval_id: string | null;
  applied_at: string | null;
}

export interface BankChangeApprovalOption {
  id: string;
  status: string;
}

export interface BankChangePanelProps {
  me: MeResponse;
  invoice: InvoiceDetail | null;
  requests: BankChangeItemOut[];
  approvedBankChangeApprovals?: BankChangeApprovalOption[];
  busy: boolean;
  onCreateRequest: (vendorId: string, accountNumber: string, ifsc: string) => void;
  onConfirmVerification?: (sessionId: string, code: string) => void;
  onApplyRequest?: (bcrId: string, approvalId: string) => void;
  onRejectRequest: (bcrId: string, targetState: "REJECTED" | "FRAUD_REVIEW" | "CANCELLED") => void;
}

export function BankChangePanel({
  me,
  invoice,
  requests,
  approvedBankChangeApprovals = [],
  busy,
  onCreateRequest,
  onConfirmVerification,
  onApplyRequest,
  onRejectRequest,
}: BankChangePanelProps): ReactElement | null {
  const [accountNumber, setAccountNumber] = useState("");
  const [ifsc, setIfsc] = useState("");
  const [codes, setCodes] = useState<Record<string, string>>({});
  const [selectedApprovalId, setSelectedApprovalId] = useState<string>("");

  if (!invoice || !invoice.vendor_id) {
    return null;
  }
  const vendorId = invoice.vendor_id;
  const canCreate = hasPermission(me, "bank_change.create");
  const canVerify = hasPermission(me, "bank_change.verify");
  const canApply = hasPermission(me, "bank_change.apply");
  const canReject = hasPermission(me, "bank_change.reject");

  return (
    <section className="pr-card" aria-label="Vendor bank changes" style={{ marginTop: 16 }}>
      <div className="pr-row">
        <h2 style={{ margin: 0, fontSize: 16 }}>Vendor Bank-Change Workflow</h2>
        <span className="pr-muted pr-mono">Vendor {vendorId.slice(0, 8)}</span>
      </div>

      <div className="pr-row" style={{ marginTop: 10 }}>
        <input
          className="pr-input"
          style={{ flex: 1 }}
          type="text"
          placeholder="New account number"
          value={accountNumber}
          onChange={(e) => setAccountNumber(e.target.value)}
        />
        <input
          className="pr-input"
          style={{ width: 150 }}
          type="text"
          placeholder="IFSC (11 chars)"
          value={ifsc}
          onChange={(e) => setIfsc(e.target.value)}
        />
        <button
          type="button"
          className="pr-btn pr-btn-primary"
          disabled={busy || !canCreate || accountNumber.trim().length < 4 || ifsc.trim().length !== 11}
          onClick={() => {
            onCreateRequest(vendorId, accountNumber.trim(), ifsc.trim().toUpperCase());
            setAccountNumber("");
            setIfsc("");
          }}
        >
          Request Bank Change
        </button>
      </div>

      {requests.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 10 }}>
          No bank-change requests for this vendor.
        </p>
      ) : (
        <table className="pr-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>State</th>
              <th>IFSC</th>
              <th>Last 4</th>
              <th>Verify / Apply</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {requests.map((r) => {
              const terminal = ["APPLIED", "REJECTED", "CANCELLED", "EXPIRED"].includes(r.state);
              const codeVal = codes[r.id] ?? "";
              return (
                <tr key={r.id}>
                  <td>
                    <span className={`pr-badge pr-badge-${statusBadgeTone(r.state)}`}>
                      {r.state}
                    </span>
                  </td>
                  <td className="pr-mono">{r.requested_ifsc}</td>
                  <td className="pr-mono">••••{r.requested_last4}</td>
                  <td>
                    {r.state === "VERIFYING" && r.verification_session_id && canVerify && onConfirmVerification ? (
                      <div className="pr-row">
                        <input
                          className="pr-input"
                          style={{ width: 110 }}
                          type="text"
                          placeholder="Code"
                          value={codeVal}
                          onChange={(e) => setCodes((prev) => ({ ...prev, [r.id]: e.target.value }))}
                        />
                        <button
                          type="button"
                          className="pr-btn"
                          disabled={busy || !codeVal.trim()}
                          onClick={() => onConfirmVerification(r.verification_session_id!, codeVal.trim())}
                        >
                          Confirm Verify
                        </button>
                      </div>
                    ) : r.state === "VERIFIED_CALLBACK" && canApply && onApplyRequest ? (
                      <div className="pr-row">
                        <select
                          className="pr-input"
                          aria-label="Approved bank-change approval"
                          value={selectedApprovalId || approvedBankChangeApprovals[0]?.id || ""}
                          onChange={(e) => setSelectedApprovalId(e.target.value)}
                        >
                          {approvedBankChangeApprovals.map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.id.slice(0, 8)} ({a.status})
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="pr-btn pr-btn-primary"
                          disabled={busy || !(selectedApprovalId || approvedBankChangeApprovals[0]?.id)}
                          onClick={() =>
                            onApplyRequest(
                              r.id,
                              selectedApprovalId || approvedBankChangeApprovals[0]!.id,
                            )
                          }
                        >
                          Apply
                        </button>
                      </div>
                    ) : (
                      <span className="pr-muted">-</span>
                    )}
                  </td>
                  <td>
                    {!terminal && canReject ? (
                      <button
                        type="button"
                        className="pr-btn pr-btn-danger"
                        disabled={busy}
                        onClick={() => onRejectRequest(r.id, "REJECTED")}
                      >
                        Reject
                      </button>
                    ) : (
                      <span className="pr-muted">-</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}
