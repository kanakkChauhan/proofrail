import type { ReactElement } from "react";

import { statusBadgeTone } from "../lib/format";
import type { InvoiceSummary } from "../lib/types";

export interface InvoiceQueueProps {
  invoices: InvoiceSummary[];
  selectedId: string | null;
  statusFilter: string;
  searchText: string;
  onStatusFilterChange: (status: string) => void;
  onSearchTextChange: (value: string) => void;
  onSelect: (invoiceId: string) => void;
}

const FILTER_OPTIONS = [
  "ALL",
  "VALIDATING",
  "EXCEPTION",
  "PENDING_APPROVAL",
  "READY_FOR_PAYMENT",
];

export function InvoiceQueue({
  invoices,
  selectedId,
  statusFilter,
  searchText,
  onStatusFilterChange,
  onSearchTextChange,
  onSelect,
}: InvoiceQueueProps): ReactElement {
  const q = searchText.trim().toLowerCase();
  const visible = invoices.filter((inv) => {
    if (statusFilter !== "ALL" && inv.status !== statusFilter) {
      return false;
    }
    if (!q) {
      return true;
    }
    return (
      inv.invoice_number_norm.toLowerCase().includes(q) ||
      inv.id.toLowerCase().includes(q) ||
      inv.fiscal_year.toLowerCase().includes(q)
    );
  });

  return (
    <aside className="pr-card" aria-label="Invoice queue">
      <div className="pr-row">
        <h2 style={{ margin: 0, fontSize: 16 }}>Invoice Queue</h2>
        <span className="pr-muted">{visible.length} shown</span>
      </div>

      <div className="pr-field" style={{ marginTop: 10 }}>
        <label htmlFor="pr-queue-search">Filter</label>
        <input
          id="pr-queue-search"
          className="pr-input"
          type="search"
          placeholder="Invoice number or UUID..."
          value={searchText}
          onChange={(e) => onSearchTextChange(e.target.value)}
        />
      </div>

      <div className="pr-row" style={{ gap: 4 }}>
        {FILTER_OPTIONS.map((opt) => (
          <button
            key={opt}
            type="button"
            className={`pr-btn ${statusFilter === opt ? "pr-btn-primary" : ""}`}
            onClick={() => onStatusFilterChange(opt)}
          >
            {opt}
          </button>
        ))}
      </div>

      {visible.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 14 }}>
          No invoices match the current filter.
        </p>
      ) : (
        <ul className="pr-queue-list">
          {visible.map((inv) => {
            const tone = statusBadgeTone(inv.status);
            return (
              <li key={inv.id}>
                <button
                  type="button"
                  className="pr-queue-item"
                  aria-current={selectedId === inv.id ? "true" : undefined}
                  onClick={() => onSelect(inv.id)}
                >
                  <div className="pr-row">
                    <strong>{inv.invoice_number_norm}</strong>
                    <span className={`pr-badge pr-badge-${tone}`}>{inv.status}</span>
                  </div>
                  <div className="pr-muted">
                    FY {inv.fiscal_year} · <span className="pr-mono">{inv.id.slice(0, 8)}</span>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
