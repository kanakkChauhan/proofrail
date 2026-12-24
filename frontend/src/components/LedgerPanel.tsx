import type { ReactElement } from "react";

import { hasPermission } from "../lib/format";
import type { InvoiceDetail, MeResponse } from "../lib/types";

export interface EvidencePackSummaryOut {
  id: string;
  invoice_id: string;
  evidence_epoch: number;
  pack_version: string;
  pack_sha256_hex: string;
  audit_chain_valid: boolean;
  created_at: string;
}

export interface LedgerPanelProps {
  me: MeResponse;
  invoice: InvoiceDetail | null;
  packs: EvidencePackSummaryOut[];
  busy: boolean;
  onSealPack: (invoiceId: string) => void;
  onVerifyPack: (packId: string) => void;
}

export function LedgerPanel({
  me,
  invoice,
  packs,
  busy,
  onSealPack,
  onVerifyPack,
}: LedgerPanelProps): ReactElement | null {
  if (!invoice) {
    return null;
  }
  const canRead = hasPermission(me, "ledger.read");
  const canExport = hasPermission(me, "ledger.export");
  if (!canRead && !canExport) {
    return null;
  }

  return (
    <section className="pr-card" aria-label="Provenance ledger" style={{ marginTop: 16 }}>
      <div className="pr-row">
        <h2 style={{ margin: 0, fontSize: 16 }}>Provenance Ledger &amp; Evidence Packs</h2>
        <button
          type="button"
          className="pr-btn pr-btn-primary"
          disabled={busy || !canExport}
          onClick={() => onSealPack(invoice.id)}
        >
          Seal Evidence Pack
        </button>
      </div>

      {packs.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 10 }}>
          No sealed evidence packs for this invoice yet.
        </p>
      ) : (
        <table className="pr-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>Epoch</th>
              <th>SHA-256</th>
              <th>Audit Chain</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {packs.map((p) => (
              <tr key={p.id}>
                <td className="pr-mono">E{p.evidence_epoch}</td>
                <td className="pr-mono">{p.pack_sha256_hex.slice(0, 16)}…</td>
                <td>
                  <span className={`pr-badge ${p.audit_chain_valid ? "pr-badge-ok" : "pr-badge-err"}`}>
                    {p.audit_chain_valid ? "CHAIN_OK" : "INVALID"}
                  </span>
                </td>
                <td>
                  <button
                    type="button"
                    className="pr-btn"
                    disabled={busy || !canRead}
                    onClick={() => onVerifyPack(p.id)}
                  >
                    Verify Hash
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
