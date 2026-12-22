import { useState } from "react";
import type { FormEvent, ReactElement } from "react";

import { APP_TITLE } from "../appMeta";

export interface LoginPanelProps {
  onLogin: (orgSlug: string, email: string, password: string) => Promise<void>;
  errorMessage: string | null;
  busy: boolean;
}

export function LoginPanel({ onLogin, errorMessage, busy }: LoginPanelProps): ReactElement {
  const [orgSlug, setOrgSlug] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    await onLogin(orgSlug.trim(), email.trim(), password);
  }

  return (
    <main className="pr-login-wrap">
      <section className="pr-card" aria-label="Sign in">
        <h1>{APP_TITLE} Control Console</h1>
        <p className="pr-muted">
          Sign in with your tenant slug and credentials to review invoices, claims, and proposals.
        </p>

        {errorMessage ? (
          <div className="pr-banner pr-banner-error" role="alert">
            {errorMessage}
          </div>
        ) : null}

        <form onSubmit={(e) => void handleSubmit(e)}>
          <div className="pr-field">
            <label htmlFor="pr-org-slug">Organization Slug</label>
            <input
              id="pr-org-slug"
              className="pr-input"
              type="text"
              required
              autoComplete="organization"
              value={orgSlug}
              onChange={(e) => setOrgSlug(e.target.value)}
              placeholder="acme-india"
            />
          </div>

          <div className="pr-field">
            <label htmlFor="pr-email">Email</label>
            <input
              id="pr-email"
              className="pr-input"
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="reviewer@company.example"
            />
          </div>

          <div className="pr-field">
            <label htmlFor="pr-password">Password</label>
            <input
              id="pr-password"
              className="pr-input"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <button className="pr-btn pr-btn-primary" type="submit" disabled={busy}>
            {busy ? "Signing in..." : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );
}
