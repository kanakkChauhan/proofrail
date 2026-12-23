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

export interface BankChangePanelProps {
  me: MeResponse;
  invoice: InvoiceDetail | null;
  requests: BankChangeItemOut[];
  busy: boolean;
  onCreateRequest: (vendorId: string, accountNumber: string, ifsc: string) => void;
  onRejectRequest: (bcrId: string, targetState: "REJECTED" | "FRAUD_REVIEW" | "CANCELLED") => void;
}

export function BankChangePanel({
  me,
  invoice,
  requests,
  busy,
  onCreateRequest,
  onRejectRequest,
}: BankChangePanelProps): ReactElement | null {
  const [accountNumber, setAccountNumber] = useState("");
  const [ifsc, setIfsc] = useState("");

  if (!invoice || !invoice.vendor_id) {
    return null;
  }
  const vendorId = invoice.vendor_id;
  const canCreate = hasPermission(me, "bank_change.create");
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
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {requests.map((r) => {
              const terminal = ["APPLIED", "REJECTED", "CANCELLED", "EXPIRED"].includes(r.state);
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
