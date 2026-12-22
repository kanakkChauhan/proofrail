import type { ReactElement } from "react";

import { APP_TITLE } from "../appMeta";
import { formatMicroUsd, sumCounts } from "../lib/format";
import type { MeResponse, OpsSummaryOut } from "../lib/types";

export interface OpsBarProps {
  me: MeResponse;
  ops: OpsSummaryOut | null;
  refreshing: boolean;
  onRefresh: () => void;
  onLogout: () => void;
}

export function OpsBar({ me, ops, refreshing, onRefresh, onLogout }: OpsBarProps): ReactElement {
  const totalInvoices = ops ? sumCounts(ops.invoices_by_status) : 0;
  const openProposals = ops ? (ops.agent_proposals_by_status["proposed"] ?? 0) : 0;

  return (
    <header className="pr-ops-bar">
      <div className="pr-brand">
        <h1>{APP_TITLE} AP Review</h1>
        <span>
          {me.display_name} ({me.roles.join(", ") || "no roles"})
        </span>
      </div>

      <div className="pr-metrics-strip" aria-label="Live observability metrics">
        <div className="pr-metric">
          <span className="pr-muted">Invoices</span>
          <strong>{totalInvoices}</strong>
        </div>
        <div className="pr-metric">
          <span className="pr-muted">Open Proposals</span>
          <strong>{openProposals}</strong>
        </div>
        <div className="pr-metric">
          <span className="pr-muted">Active Policies</span>
          <strong>{ops ? ops.active_policy_count : "-"}</strong>
        </div>
        <div className="pr-metric">
          <span className="pr-muted">AI Spend</span>
          <strong>{ops ? formatMicroUsd(ops.total_ai_cost_micro_usd) : "-"}</strong>
        </div>
        <div className="pr-metric">
          <span className="pr-muted">HTTP p95</span>
          <strong>{ops ? `${ops.http_metrics.p95_latency_ms} ms` : "-"}</strong>
        </div>
        <div className="pr-metric">
          <span className="pr-muted">Audit Chain</span>
          {ops ? (
            <span className={`pr-badge ${ops.audit_chain_valid ? "pr-badge-ok" : "pr-badge-danger"}`}>
              {ops.audit_chain_valid ? `VALID (${ops.audit_event_count})` : "BROKEN"}
            </span>
          ) : (
            <strong>-</strong>
          )}
        </div>
      </div>

      <div className="pr-row">
        <button className="pr-btn" type="button" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? "Refreshing..." : "Refresh"}
        </button>
        <button className="pr-btn" type="button" onClick={onLogout}>
          Sign out
        </button>
      </div>
    </header>
  );
}
