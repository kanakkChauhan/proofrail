import { useState } from "react";
import type { ReactElement } from "react";

import { formatPaiseToInr, hasPermission, statusBadgeTone } from "../lib/format";
import type { InvoiceDetail, MeResponse } from "../lib/types";

export interface PaymentItemOut {
  id: string;
  invoice_id: string;
  amount_paise: number;
  currency: string;
  ifsc: string;
  idempotency_key: string;
  status: string;
  evidence_epoch: number;
  approval_id: string;
  fact_version_id: string;
  erp_reference: string | null;
  failure_reason: string | null;
  sent_at: string | null;
  confirmed_at: string | null;
}

export interface PaymentPanelProps {
  me: MeResponse;
  invoice: InvoiceDetail | null;
  payments: PaymentItemOut[];
  busy: boolean;
  onCreatePayment: (amountPaise: number, idempotencyKey: string) => void;
  onReconcile: () => void;
}

export function PaymentPanel({
  me,
  invoice,
  payments,
  busy,
  onCreatePayment,
  onReconcile,
}: PaymentPanelProps): ReactElement | null {
  const [customKey, setCustomKey] = useState("");
  if (!invoice) {
    return null;
  }
  const canCreate =
    hasPermission(me, "payment.create") &&
    invoice.status === "APPROVED" &&
    invoice.version !== null;
  const canReconcile = hasPermission(me, "payment.reconcile");
  const defaultKey = `pay-${invoice.id.slice(0, 8)}-v${invoice.version?.version_no ?? 1}`;

  return (
    <section className="pr-card" aria-label="Payment instructions" style={{ marginTop: 16 }}>
      <div className="pr-row">
        <h2 style={{ margin: 0, fontSize: 16 }}>Payments & Simulated ERP</h2>
        <button
          type="button"
          className="pr-btn"
          disabled={busy || !canReconcile}
          onClick={onReconcile}
        >
          Reconcile Stale Payments
        </button>
      </div>

      <div className="pr-row" style={{ marginTop: 10 }}>
        <input
          className="pr-input"
          style={{ flex: 1 }}
          type="text"
          placeholder={`Idempotency key (default: ${defaultKey})`}
          value={customKey}
          onChange={(e) => setCustomKey(e.target.value)}
        />
        <button
          type="button"
          className="pr-btn pr-btn-primary"
          disabled={busy || !canCreate}
          onClick={() => {
            if (!invoice.version) return;
            onCreatePayment(
              invoice.version.grand_total_paise,
              customKey.trim() || defaultKey,
            );
          }}
        >
          Submit Payment
        </button>
      </div>

      {payments.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 10 }}>
          No payment instructions for this invoice yet.
        </p>
      ) : (
        <table className="pr-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>Status</th>
              <th>Amount</th>
              <th>IFSC</th>
              <th>ERP Ref</th>
              <th>Key</th>
            </tr>
          </thead>
          <tbody>
            {payments.map((p) => (
              <tr key={p.id}>
                <td>
                  <span className={`pr-badge pr-badge-${statusBadgeTone(p.status)}`}>
                    {p.status}
                  </span>
                </td>
                <td>{formatPaiseToInr(p.amount_paise)}</td>
                <td className="pr-mono">{p.ifsc}</td>
                <td className="pr-mono">{p.erp_reference ?? "-"}</td>
                <td className="pr-mono">{p.idempotency_key}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
