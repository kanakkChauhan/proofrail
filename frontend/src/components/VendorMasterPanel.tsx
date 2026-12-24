import { useState } from "react";
import type { ReactElement } from "react";

import { hasPermission, statusBadgeTone } from "../lib/format";
import type { MeResponse } from "../lib/types";

export interface VendorSummaryOut {
  id: string;
  code: string;
  legal_name: string;
  trade_name: string | null;
  gstin: string | null;
  pan: string | null;
  state_code: string | null;
  status: "active" | "on_hold" | "blocked";
  row_version: number;
  evidence_epoch: number;
  active_contact_count: number;
  primary_ifsc: string | null;
  primary_last4: string | null;
}

export interface VendorContactOut {
  id: string;
  vendor_id: string;
  kind: "phone" | "email";
  value: string;
  label: string | null;
  registered_via: string;
  status: "active" | "frozen" | "superseded";
  registered_at: string;
}

export interface MaskedBankAccountOut {
  id: string;
  account_last4: string;
  ifsc: string;
  bank_name: string | null;
  is_primary: boolean;
  status: string;
  fact_version_id: string;
}

export interface VendorDetailOut {
  vendor: VendorSummaryOut;
  contacts: VendorContactOut[];
  bank_accounts: MaskedBankAccountOut[];
}

export interface VendorMasterPanelProps {
  me: MeResponse;
  detail: VendorDetailOut | null;
  busy: boolean;
  onUpdateVendorStatus: (vendorId: string, status: "active" | "on_hold" | "blocked") => void;
  onRegisterContact: (vendorId: string, kind: "phone" | "email", value: string, label: string) => void;
  onUpdateContactStatus: (
    vendorId: string,
    contactId: string,
    status: "active" | "frozen" | "superseded",
  ) => void;
}

export function VendorMasterPanel({
  me,
  detail,
  busy,
  onUpdateVendorStatus,
  onRegisterContact,
  onUpdateContactStatus,
}: VendorMasterPanelProps): ReactElement | null {
  const [kind, setKind] = useState<"phone" | "email">("phone");
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");

  if (!detail) {
    return null;
  }
  const canRead = hasPermission(me, "vendor.read");
  const canManage = hasPermission(me, "vendor.manage");
  if (!canRead && !canManage) {
    return null;
  }
  const { vendor, contacts } = detail;

  return (
    <section className="pr-card" aria-label="Vendor master and contacts" style={{ marginTop: 16 }}>
      <div className="pr-row">
        <div>
          <h2 style={{ margin: 0, fontSize: 16 }}>Vendor Master &amp; Pre-Registered Contacts</h2>
          <p className="pr-muted" style={{ margin: "4px 0 0" }}>
            {vendor.legal_name} ({vendor.code}) · Epoch E{vendor.evidence_epoch}
            {vendor.primary_ifsc && vendor.primary_last4
              ? ` · Primary ${vendor.primary_ifsc} ••••${vendor.primary_last4}`
              : ""}
          </p>
        </div>
        <div className="pr-row">
          <span className={`pr-badge pr-badge-${statusBadgeTone(vendor.status)}`}>
            {vendor.status.toUpperCase()}
          </span>
          {canManage && vendor.status !== "active" && (
            <button
              type="button"
              className="pr-btn pr-btn-primary"
              disabled={busy}
              onClick={() => onUpdateVendorStatus(vendor.id, "active")}
            >
              Activate Vendor
            </button>
          )}
          {canManage && vendor.status !== "on_hold" && (
            <button
              type="button"
              className="pr-btn"
              disabled={busy}
              onClick={() => onUpdateVendorStatus(vendor.id, "on_hold")}
            >
              Place On Hold
            </button>
          )}
          {canManage && vendor.status !== "blocked" && (
            <button
              type="button"
              className="pr-btn pr-btn-danger"
              disabled={busy}
              onClick={() => onUpdateVendorStatus(vendor.id, "blocked")}
            >
              Block Vendor
            </button>
          )}
        </div>
      </div>

      {canManage && (
        <div className="pr-row" style={{ marginTop: 10 }}>
          <select
            className="pr-input"
            aria-label="Contact kind"
            value={kind}
            onChange={(e) => setKind(e.target.value as "phone" | "email")}
          >
            <option value="phone">Phone</option>
            <option value="email">Email</option>
          </select>
          <input
            className="pr-input"
            style={{ flex: 1 }}
            type="text"
            placeholder={kind === "phone" ? "+919876543210" : "treasury@vendor.example"}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <input
            className="pr-input"
            style={{ width: 160 }}
            type="text"
            placeholder="Label (optional)"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
          />
          <button
            type="button"
            className="pr-btn pr-btn-primary"
            disabled={busy || value.trim().length < 3}
            onClick={() => {
              onRegisterContact(vendor.id, kind, value.trim(), label.trim());
              setValue("");
              setLabel("");
            }}
          >
            Register Contact
          </button>
        </div>
      )}

      {contacts.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 10 }}>
          No pre-registered contacts on file for this vendor.
        </p>
      ) : (
        <table className="pr-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>Kind</th>
              <th>Value</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {contacts.map((c) => (
              <tr key={c.id}>
                <td>{c.kind}</td>
                <td className="pr-mono">
                  {c.value}
                  {c.label ? ` (${c.label})` : ""}
                </td>
                <td>
                  <span className={`pr-badge pr-badge-${statusBadgeTone(c.status)}`}>
                    {c.status}
                  </span>
                </td>
                <td>
                  {canManage && c.status !== "superseded" ? (
                    <div className="pr-row">
                      {c.status === "active" ? (
                        <button
                          type="button"
                          className="pr-btn"
                          disabled={busy}
                          onClick={() => onUpdateContactStatus(vendor.id, c.id, "frozen")}
                        >
                          Freeze
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="pr-btn"
                          disabled={busy}
                          onClick={() => onUpdateContactStatus(vendor.id, c.id, "active")}
                        >
                          Reactivate
                        </button>
                      )}
                      <button
                        type="button"
                        className="pr-btn pr-btn-danger"
                        disabled={busy}
                        onClick={() => onUpdateContactStatus(vendor.id, c.id, "superseded")}
                      >
                        Supersede
                      </button>
                    </div>
                  ) : (
                    <span className="pr-muted">-</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
