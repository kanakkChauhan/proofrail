import { useCallback, useEffect, useMemo, useState } from "react";
import type { ReactElement } from "react";

import { ApprovalsPanel, type ApprovalItemOut } from "./components/ApprovalsPanel";
import { InvoiceQueue } from "./components/InvoiceQueue";
import { PaymentPanel, type PaymentItemOut } from "./components/PaymentPanel";
import { BankChangePanel, type BankChangeItemOut } from "./components/BankChangePanel";
import { LedgerPanel, type EvidencePackSummaryOut } from "./components/LedgerPanel";
import { VendorMasterPanel, type VendorDetailOut } from "./components/VendorMasterPanel";
import { InvoiceReviewPanel } from "./components/InvoiceReviewPanel";
import { LoginPanel } from "./components/LoginPanel";
import { OpsBar } from "./components/OpsBar";
import { ApiClientError, ProofrailApiClient } from "./lib/api";
import { hasPermission } from "./lib/format";
import type {
  AgentProposalOut,
  AuditEventOut,
  InvoiceClaimsResponse,
  InvoiceDetail,
  InvoiceSummary,
  MeResponse,
  OpsSummaryOut,
  PolicyCitationOut,
  PolicyDocumentOut,
} from "./lib/types";

function describeError(err: unknown): string {
  if (err instanceof ApiClientError) {
    return `${err.code}: ${err.message}${err.requestId ? ` (${err.requestId})` : ""}`;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "Unexpected error";
}

export function App(): ReactElement {
  const api = useMemo(() => new ProofrailApiClient(), []);

  const [booting, setBooting] = useState(true);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loginError, setLoginError] = useState<string | null>(null);
  const [loginBusy, setLoginBusy] = useState(false);

  const [ops, setOps] = useState<OpsSummaryOut | null>(null);
  const [invoices, setInvoices] = useState<InvoiceSummary[]>([]);
  const [policies, setPolicies] = useState<PolicyDocumentOut[]>([]);
  const [policyHits, setPolicyHits] = useState<PolicyCitationOut[]>([]);

  const [statusFilter, setStatusFilter] = useState("ALL");
  const [searchText, setSearchText] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [detail, setDetail] = useState<InvoiceDetail | null>(null);
  const [claims, setClaims] = useState<InvoiceClaimsResponse | null>(null);
  const [proposals, setProposals] = useState<AgentProposalOut[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItemOut[]>([]);
  const [payments, setPayments] = useState<PaymentItemOut[]>([]);
  const [bankChanges, setBankChanges] = useState<BankChangeItemOut[]>([]);
  const [bcrApprovals, setBcrApprovals] = useState<ApprovalItemOut[]>([]);
  const [evidencePacks, setEvidencePacks] = useState<EvidencePackSummaryOut[]>([]);
  const [vendorDetail, setVendorDetail] = useState<VendorDetailOut | null>(null);
  const [auditEvents, setAuditEvents] = useState<AuditEventOut[]>([]);

  const [refreshing, setRefreshing] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [panelError, setPanelError] = useState<string | null>(null);

  const loadSelectedInvoice = useCallback(
    async (invoiceId: string, principal: MeResponse) => {
      try {
        const [invDetail, invClaims, invApprovals] = await Promise.all([
          api.getInvoice(invoiceId),
          api.getInvoiceClaims(invoiceId),
          api.listApprovals(invoiceId, 20),
        ]);
        setApprovals(invApprovals);
        setDetail(invDetail);
        setClaims(invClaims);
        if (hasPermission(principal, "audit.read")) {
          setAuditEvents(await api.listAuditEvents(invoiceId, 25));
        } else {
          setAuditEvents([]);
        }
        if (hasPermission(principal, "payment.read")) {
          setPayments(await api.listPayments(invoiceId, 20));
        } else {
          setPayments([]);
        }
        if (invDetail.vendor_id && hasPermission(principal, "bank_change.read")) {
          const [bcrs, bcrApprs] = await Promise.all([
            api.listBankChanges(invDetail.vendor_id, 20),
            api.listApprovals(undefined, 20, "bank_change_request"),
          ]);
          setBankChanges(bcrs);
          setBcrApprovals(bcrApprs.filter((a) => a.status === "approved"));
        } else {
          setBankChanges([]);
          setBcrApprovals([]);
        }

        if (invDetail.vendor_id && hasPermission(principal, "vendor.read")) {
          setVendorDetail(await api.getVendor(invDetail.vendor_id));
        } else {
          setVendorDetail(null);
        }

        if (hasPermission(principal, "ledger.read")) {
          setEvidencePacks(await api.listEvidencePacks(invoiceId, 20));
        } else {
          setEvidencePacks([]);
        }

        if (hasPermission(principal, "agent.read")) {
          setProposals(await api.listProposals(invoiceId));
        } else {
          setProposals([]);
        }
      } catch (err) {
        setPanelError(describeError(err));
      }
    },
    [api],
  );

  const refreshWorkspace = useCallback(
    async (principal: MeResponse, keepSelectedId: string | null) => {
      setRefreshing(true);
      setPanelError(null);
      try {
        const [invList, opsSummary] = await Promise.all([
          api.listInvoices(50),
          api.getOpsSummary(),
        ]);
        setInvoices(invList);
        setOps(opsSummary);

        if (hasPermission(principal, "policy.read")) {
          setPolicies(await api.listPolicies());
        } else {
          setPolicies([]);
        }

        const nextId =
          keepSelectedId && invList.some((i) => i.id === keepSelectedId)
            ? keepSelectedId
            : (invList[0]?.id ?? null);
        setSelectedId(nextId);
        if (nextId) {
          await loadSelectedInvoice(nextId, principal);
        } else {
          setDetail(null);
          setClaims(null);
          setProposals([]);
          setAuditEvents([]);
        }
      } catch (err) {
        setPanelError(describeError(err));
      } finally {
        setRefreshing(false);
      }
    },
    [api, loadSelectedInvoice],
  );

  useEffect(() => {
    let active = true;
    async function bootstrap(): Promise<void> {
      try {
        const principal = await api.me();
        if (!active) {
          return;
        }
        setMe(principal);
        await refreshWorkspace(principal, null);
      } catch {
        if (active) {
          setMe(null);
        }
      } finally {
        if (active) {
          setBooting(false);
        }
      }
    }
    void bootstrap();
    return () => {
      active = false;
    };
  }, [api, refreshWorkspace]);

  async function handleLogin(orgSlug: string, email: string, password: string): Promise<void> {
    setLoginBusy(true);
    setLoginError(null);
    try {
      await api.login(orgSlug, email, password);
      const principal = await api.me();
      setMe(principal);
      await refreshWorkspace(principal, null);
    } catch (err) {
      setLoginError(describeError(err));
    } finally {
      setLoginBusy(false);
    }
  }

  async function handleLogout(): Promise<void> {
    try {
      await api.logout();
    } catch {
      // Clear local state regardless.
    }
    setMe(null);
    setOps(null);
    setInvoices([]);
    setDetail(null);
    setClaims(null);
    setProposals([]);
    setAuditEvents([]);
  }

  async function runAction(label: string, fn: () => Promise<string>): Promise<void> {
    if (!me || !selectedId) {
      return;
    }
    setBusyAction(label);
    setFeedback(null);
    setPanelError(null);
    try {
      const msg = await fn();
      setFeedback(msg);
      await refreshWorkspace(me, selectedId);
    } catch (err) {
      setPanelError(describeError(err));
    } finally {
      setBusyAction(null);
    }
  }

  if (booting) {
    return (
      <main className="pr-shell">
        <p className="pr-muted">Loading Proofrail workspace...</p>
      </main>
    );
  }

  if (!me) {
    return <LoginPanel onLogin={handleLogin} errorMessage={loginError} busy={loginBusy} />;
  }

  return (
    <div className="pr-shell">
      <OpsBar
        me={me}
        ops={ops}
        refreshing={refreshing}
        onRefresh={() => void refreshWorkspace(me, selectedId)}
        onLogout={() => void handleLogout()}
      />

      <main className="pr-grid">
        <InvoiceQueue
          invoices={invoices}
          selectedId={selectedId}
          statusFilter={statusFilter}
          searchText={searchText}
          onStatusFilterChange={setStatusFilter}
          onSearchTextChange={setSearchText}
          onSelect={(id) => {
            setSelectedId(id);
            setFeedback(null);
            setPanelError(null);
            void loadSelectedInvoice(id, me);
          }}
        />

        <InvoiceReviewPanel
          me={me}
          invoice={detail}
          claims={claims}
          proposals={proposals}
          policies={policies}
          policyHits={policyHits}
          auditEvents={auditEvents}
          busyAction={busyAction}
          feedbackMessage={feedback}
          errorMessage={panelError}
          onRunPolicyCheck={() => {
            if (!selectedId) return;
            void runAction("policy", async () => {
              const r = await api.runPolicyCheck(selectedId);
              return `Policy check: requires ${r.required_role} (${r.min_approvals} approval), ${r.claim_ids.length} claim(s) recorded.`;
            });
          }}
          onRunGuard={() => {
            if (!selectedId) return;
            void runAction("guard", async () => {
              const r = await api.runGuard(selectedId);
              return `Guard verdict: ${r.verdict} (${r.from_status} -> ${r.to_status}).`;
            });
          }}
          onRunMatch={() => {
            if (!selectedId) return;
            void runAction("match", async () => {
              const r = await api.runMatch(selectedId);
              return `3-way match: ${r.from_status} -> ${r.to_status}${r.issue_codes.length ? ` (${r.issue_codes.join(", ")})` : ""}.`;
            });
          }}
          onRunAgent={() => {
            if (!selectedId) return;
            void runAction("agent", async () => {
              const r = await api.investigateInvoice(selectedId);
              return `Agent run ${r.status} in ${r.step_count} step(s): ${r.proposal_status ?? r.error_code ?? "done"}.`;
            });
          }}
          onReviewProposal={(proposalId, decision, note) => {
            void runAction("review", async () => {
              const r = await api.reviewProposal(proposalId, decision, note);
              return `Proposal ${r.id.slice(0, 8)} marked ${r.status}.`;
            });
          }}
          onSearchPolicies={(q) => {
            void (async () => {
              setPanelError(null);
              try {
                setPolicyHits(await api.searchPolicies(q, 5));
              } catch (err) {
                setPanelError(describeError(err));
              }
            })();
          }}
        />
        <PaymentPanel
          me={me}
          invoice={detail}
          payments={payments}
          busy={busyAction !== null}
          onCreatePayment={(amountPaise, idempotencyKey) => {
            if (!selectedId) return;
            void runAction("payment-create", async () => {
              const r = await api.createPayment(selectedId, amountPaise, idempotencyKey);
              return `Payment ${r.id.slice(0, 8)} is ${r.status} (${r.erp_reference ?? "pending"}).`;
            });
          }}
          onReconcile={() => {
            void runAction("payment-reconcile", async () => {
              const r = await api.reconcilePayments();
              return `Reconciled ${r.checked}: ${r.confirmed} confirmed, ${r.failed} failed, ${r.still_pending} pending.`;
            });
          }}
        />
        <VendorMasterPanel
          me={me}
          detail={vendorDetail}
          busy={busyAction !== null}
          onUpdateVendorStatus={(vid, status) => {
            void runAction("vendor-status", async () => {
              const r = await api.updateVendorStatus(vid, status);
              return `Vendor ${r.code} is now ${r.status} (epoch E${r.evidence_epoch}).`;
            });
          }}
          onRegisterContact={(vid, kind, val, lbl) => {
            void runAction("vendor-contact-add", async () => {
              const r = await api.registerVendorContact(vid, kind, val, lbl);
              return `Registered ${r.kind} contact ${r.value}.`;
            });
          }}
          onUpdateContactStatus={(vid, cid, status) => {
            void runAction("vendor-contact-status", async () => {
              const r = await api.updateVendorContactStatus(vid, cid, status);
              return `Contact ${r.value} marked ${r.status}.`;
            });
          }}
        />
        <BankChangePanel
          me={me}
          invoice={detail}
          requests={bankChanges}
          approvedBankChangeApprovals={bcrApprovals}
          busy={busyAction !== null}
          onConfirmVerification={(sessionId, code) => {
            void runAction("bcr-confirm", async () => {
              const r = await api.confirmBankChangeVerification(sessionId, code);
              return `Verification ${r.session_id.slice(0, 8)} is now ${r.status}.`;
            });
          }}
          onApplyRequest={(bcrId, approvalId) => {
            void runAction("bcr-apply", async () => {
              const r = await api.applyBankChange(bcrId, approvalId);
              return `Bank-change ${r.id.slice(0, 8)} applied (${r.state}).`;
            });
          }}
          onCreateRequest={(vendorId, acct, ifsc) => {
            void runAction("bcr-create", async () => {
              const r = await api.createBankChange(vendorId, acct, ifsc);
              return `Bank-change ${r.id.slice(0, 8)} submitted (${r.state}).`;
            });
          }}
          onRejectRequest={(bcrId, targetState) => {
            void runAction("bcr-reject", async () => {
              const r = await api.rejectBankChange(bcrId, targetState);
              return `Bank-change ${r.id.slice(0, 8)} marked ${r.state}.`;
            });
          }}
        />
        <LedgerPanel
          me={me}
          invoice={detail}
          packs={evidencePacks}
          busy={busyAction !== null}
          onSealPack={(invId) => {
            void runAction("ledger-seal", async () => {
              const r = await api.sealEvidencePack(invId);
              return `Evidence pack ${r.id.slice(0, 8)} sealed (${r.pack_sha256_hex.slice(0, 12)}…).`;
            });
          }}
          onVerifyPack={(packId) => {
            void runAction("ledger-verify", async () => {
              const r = await api.verifyEvidencePack(packId);
              return r.valid
                ? `Pack ${r.pack_id.slice(0, 8)} verified OK (${r.computed_sha256_hex.slice(0, 12)}…).`
                : `Pack ${r.pack_id.slice(0, 8)} FAILED verification: ${r.reason ?? "mismatch"}.`;
            });
          }}
        />
        <ApprovalsPanel
          me={me}
          approvals={approvals}
          busy={busyAction !== null}
          onRequestApproval={() => {
            if (!selectedId) return;
            void runAction("approval-req", async () => {
              const r = await api.requestApproval(selectedId);
              return `Approval ${r.id.slice(0, 8)} (${r.status}) at epoch ${r.evidence_epoch}.`;
            });
          }}
          onDecide={(approvalId, decision, reason) => {
            void runAction("approval-decide", async () => {
              const r = await api.decideApproval(approvalId, decision, reason);
              return `Approval ${r.id.slice(0, 8)} is now ${r.status}.`;
            });
          }}
        />
      </main>
    </div>
  );
}

export default App;
