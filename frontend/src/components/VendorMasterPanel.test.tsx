import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { VendorMasterPanel, type VendorDetailOut } from "./VendorMasterPanel";
import type { MeResponse } from "../lib/types";

const ADMIN: MeResponse = {
  user_id: "u-admin",
  org_id: "o-1",
  display_name: "Org Admin",
  roles: ["org_admin"],
  permissions: ["vendor.read", "vendor.manage"],
};

const DETAIL: VendorDetailOut = {
  vendor: {
    id: "v-1",
    code: "VND-001",
    legal_name: "Acme Components Pvt Ltd",
    trade_name: null,
    gstin: "27ABCDE1234F1Z5",
    pan: null,
    state_code: "27",
    status: "active",
    row_version: 2,
    evidence_epoch: 1,
    active_contact_count: 1,
    primary_ifsc: "HDFC0001234",
    primary_last4: "9012",
  },
  contacts: [
    {
      id: "c-1",
      vendor_id: "v-1",
      kind: "phone",
      value: "+919876543210",
      label: "Treasury",
      registered_via: "onboarding",
      status: "active",
      registered_at: "2026-12-24T10:00:00Z",
    },
  ],
  bank_accounts: [],
};

describe("M12 VendorMasterPanel SSR rendering", () => {
  it("renders vendor lifecycle controls, primary masked bank, and contact actions", () => {
    const html = renderToStaticMarkup(
      <VendorMasterPanel
        me={ADMIN}
        detail={DETAIL}
        busy={false}
        onUpdateVendorStatus={() => {}}
        onRegisterContact={() => {}}
        onUpdateContactStatus={() => {}}
      />,
    );
    expect(html).toContain("Acme Components Pvt Ltd");
    expect(html).toContain("HDFC0001234");
    expect(html).toContain("Place On Hold");
    expect(html).toContain("Register Contact");
    expect(html).toContain("+919876543210");
    expect(html).toContain("Freeze");
    expect(html).toContain("Supersede");
  });
});
