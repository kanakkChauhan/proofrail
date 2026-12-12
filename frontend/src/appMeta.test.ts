import { describe, expect, it } from "vitest";

import { APP_TITLE, formatPageTitle } from "./appMeta";

describe("appMeta", () => {
  it("uses Proofrail as the base title and formats section titles", () => {
    expect(APP_TITLE).toBe("Proofrail");
    expect(formatPageTitle()).toBe("Proofrail");
    expect(formatPageTitle("  Approvals  ")).toBe("Approvals | Proofrail");
  });
});
