import { useState } from "react";
import type { ReactElement } from "react";

import { hasPermission, statusBadgeTone } from "../lib/format";
import type { MeResponse } from "../lib/types";

export interface ApprovalItemOut {
  id: string;
  invoice_id: string;
  evidence_epoch: number;
  required_role: string;
  min_approvals: number;
  policy_citation_ref: string | null;
  policy_claim_ids: string[];
  status: string;
  approvals_recorded: number;
}

export interface ApprovalsPanelProps {
  me: MeResponse;
  approvals: ApprovalItemOut[];
  busy: boolean;
  onRequestApproval: () => void;
  onDecide: (approvalId: string, decision: "approve" | "reject", reason: string) => void;
}

export function ApprovalsPanel({
  me,
  approvals,
  busy,
  onRequestApproval,
  onDecide,
}: ApprovalsPanelProps): ReactElement {
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const canDecide = hasPermission(me, "invoice.approve");

  return (
    <section className="pr-card" aria-label="Approvals queue" style={{ marginTop: 16 }}>
      <div className="pr-row">
        <h2 style={{ margin: 0, fontSize: 16 }}>Approvals Queue</h2>
        <button
          type="button"
          className="pr-btn pr-btn-primary"
          disabled={busy || !canDecide}
          onClick={onRequestApproval}
        >
          Request Approval (Current Epoch)
        </button>
      </div>

      {approvals.length === 0 ? (
        <p className="pr-muted" style={{ marginTop: 10 }}>
          No approval records for this invoice yet.
        </p>
      ) : (
        approvals.map((appr) => {
          const reasonVal = reasons[appr.id] ?? "";
          const pending = appr.status === "pending";
          return (
            <article key={appr.id} className="pr-proposal" style={{ marginTop: 10 }}>
              <div className="pr-row">
                <strong>
                  Epoch {appr.evidence_epoch} · {appr.required_role} ({appr.approvals_recorded}/
                  {appr.min_approvals})
                </strong>
                <span className={`pr-badge pr-badge-${statusBadgeTone(appr.status)}`}>
                  {appr.status}
                </span>
              </div>
              <div className="pr-muted" style={{ marginTop: 4 }}>
                Citation: {appr.policy_citation_ref ?? "none"} · Claims:{" "}
                {appr.policy_claim_ids.length}
              </div>
              {pending ? (
                <div className="pr-row" style={{ marginTop: 8 }}>
                  <input
                    className="pr-input"
                    style={{ flex: 1 }}
                    type="text"
                    placeholder="Decision reason (SoD enforced on server)..."
                    value={reasonVal}
                    onChange={(e) =>
                      setReasons((prev) => ({ ...prev, [appr.id]: e.target.value }))
                    }
                  />
                  <button
                    type="button"
                    className="pr-btn pr-btn-primary"
                    disabled={busy || !canDecide}
                    onClick={() => onDecide(appr.id, "approve", reasonVal)}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    className="pr-btn pr-btn-danger"
                    disabled={busy || !canDecide}
                    onClick={() => onDecide(appr.id, "reject", reasonVal)}
                  >
                    Reject
                  </button>
                </div>
              ) : null}
            </article>
          );
        })
      )}
    </section>
  );
}
