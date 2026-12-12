# ADR-0001: Hand-Written Persisted State Machines Instead of LangGraph

- **Date:** 2026-12-12
- **Status:** Accepted

## Context
Proofrail orchestrates high-consequence accounts-payable workflows (invoice processing, bank-detail change verification, approvals, and simulated ERP payment execution). Every state transition must be deterministic, auditable, guarded by explicit authorization checks, and resilient to concurrent workers and retries.

## Decision
Use hand-written persisted state machines in PostgreSQL with compare-and-set transitions and a single bounded agent loop with a per-state tool allow-list. Do not use LangGraph or multi-agent orchestration frameworks.

## Alternatives Considered
- **LangGraph / multi-agent graph frameworks:** Adds an external orchestration abstraction that obscures database transaction boundaries, makes compare-and-set concurrency and single-transaction audit logging harder to enforce, and introduces unnecessary framework churn.

## Consequences
- State transitions, lock ordering, and audit event writes live in explicit, testable Python domain and service code.
- Every allowed tool per state is statically inspectable and enforced by the guard layer.
- More boilerplate for transition tables, offset by complete clarity and zero framework lock-in.
