import { describe, expect, it, vi } from "vitest";

import { ApiClientError, ProofrailApiClient } from "./api";

describe("ProofrailApiClient", () => {
  it("sends credentials=include, attaches X-CSRF-Token on POST, and parses domain errors", async () => {
    const mockFetch = vi.fn<typeof fetch>();
    mockFetch
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            csrf_token: "csrf-token-123",
            expires_at: "2026-12-23T00:00:00Z",
            user: { id: "u1", display_name: "Alice" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            invoice_id: "inv-1",
            verdict: "ADVANCE",
            reasons: [],
            from_status: "VALIDATING",
            to_status: "VALIDATING",
            audited: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            code: "ILLEGAL_TRANSITION",
            message: "Guard has not passed.",
          }),
          {
            status: 409,
            headers: {
              "Content-Type": "application/json",
              "x-request-id": "req-99",
            },
          },
        ),
      );

    const api = new ProofrailApiClient({ fetchImpl: mockFetch });
    const login = await api.login("acme", "alice@acme.invalid", "pw");
    expect(login.csrf_token).toBe("csrf-token-123");
    expect(api.getCsrfToken()).toBe("csrf-token-123");

    const guardRes = await api.runGuard("inv-1");
    expect(guardRes.verdict).toBe("ADVANCE");
    const guardCall = mockFetch.mock.calls[1];
    expect(guardCall?.[0]).toBe("/api/v1/invoices/inv-1/guard");
    const guardInit = guardCall?.[1];
    expect(guardInit?.credentials).toBe("include");
    expect((guardInit?.headers as Record<string, string>)["X-CSRF-Token"]).toBe("csrf-token-123");

    await expect(api.runMatch("inv-1")).rejects.toMatchObject({
      name: "ApiClientError",
      status: 409,
      code: "ILLEGAL_TRANSITION",
      requestId: "req-99",
    } satisfies Partial<ApiClientError>);
  });
});
