"""Deterministic in-process simulated ERP with test-only fault injection (M9/D-025)."""

import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.security.crypto import decrypt_account_number

FaultMode = Literal[
    "none",
    "timeout",
    "5xx",
    "duplicate_submit",
    "partial_confirm",
    "readback_mismatch",
]


class ErpTimeoutError(Exception):
    """Simulated transient ERP timeout."""


class ErpServerError(Exception):
    """Simulated transient ERP 5xx error."""


@dataclass(frozen=True)
class ErpSubmitResult:
    """Immediate acknowledgement from ERP submit."""

    erp_reference: str
    status: Literal["CONFIRMED", "PENDING"]
    duplicate: bool = False


@dataclass(frozen=True)
class ErpReadback:
    """Authoritative read-back record from ERP."""

    erp_reference: str
    status: Literal["CONFIRMED", "PENDING", "FAILED"]
    amount_paise: int
    currency: str
    payee_account_hmac: bytes


class SimulatedErpClient:
    """Deterministic in-process ERP adapter.

    Fault injection is disabled by default and cannot be enabled from HTTP requests.
    Account ciphertext is decrypted only inside `submit_payment` and never logged.
    """

    def __init__(self, *, allow_fault_injection: bool = False) -> None:
        self._allow_fault_injection = allow_fault_injection
        self._by_idempotency: dict[tuple[UUID, str], ErpReadback] = {}
        self._by_reference: dict[tuple[UUID, str], ErpReadback] = {}
        self._faults: dict[str, list[FaultMode]] = {}

    def queue_fault(self, idempotency_key: str, mode: FaultMode) -> None:
        """Test-only hook to inject a fault for the next submit with `idempotency_key`."""
        if not self._allow_fault_injection:
            raise RuntimeError("Fault injection is disabled on this ERP client.")
        self._faults.setdefault(idempotency_key, []).append(mode)

    def _pop_fault(self, idempotency_key: str) -> FaultMode:
        queue = self._faults.get(idempotency_key)
        if not queue:
            return "none"
        return queue.pop(0)

    def _make_ref(self, org_id: UUID, idempotency_key: str) -> str:
        digest = hashlib.sha256(f"{org_id}:{idempotency_key}".encode()).hexdigest()[:12].upper()
        return f"SIMERP-{digest}"

    async def submit_payment(
        self,
        *,
        org_id: UUID,
        idempotency_key: str,
        amount_paise: int,
        currency: str,
        payee_account_hmac: bytes,
        ifsc: str,
        account_enc: bytes | None = None,
        account_enc_key: bytes | None = None,
    ) -> ErpSubmitResult:
        """Submit payment idempotently to the simulated ERP."""
        _ = ifsc
        if account_enc is not None and account_enc_key is not None:
            # Decrypt strictly inside the ERP submit path; never log or persist plaintext.
            _plaintext = decrypt_account_number(account_enc, account_enc_key)
            del _plaintext

        fault = self._pop_fault(idempotency_key)
        if fault == "timeout":
            raise ErpTimeoutError("Simulated ERP request timeout.")
        if fault == "5xx":
            raise ErpServerError("Simulated ERP 503 service unavailable.")

        key = (org_id, idempotency_key)
        existing = self._by_idempotency.get(key)
        if existing is not None:
            if existing.status == "PENDING":
                settled = ErpReadback(
                    erp_reference=existing.erp_reference,
                    status="CONFIRMED",
                    amount_paise=existing.amount_paise,
                    currency=existing.currency,
                    payee_account_hmac=existing.payee_account_hmac,
                )
                self._by_idempotency[key] = settled
                self._by_reference[(org_id, settled.erp_reference)] = settled
                return ErpSubmitResult(
                    erp_reference=settled.erp_reference,
                    status="CONFIRMED",
                    duplicate=True,
                )
            return ErpSubmitResult(
                erp_reference=existing.erp_reference,
                status="CONFIRMED" if existing.status == "CONFIRMED" else "PENDING",
                duplicate=True,
            )

        ref = self._make_ref(org_id, idempotency_key)
        if fault == "partial_confirm":
            rec = ErpReadback(
                erp_reference=ref,
                status="PENDING",
                amount_paise=amount_paise,
                currency=currency,
                payee_account_hmac=payee_account_hmac,
            )
            self._by_idempotency[key] = rec
            self._by_reference[(org_id, ref)] = rec
            return ErpSubmitResult(erp_reference=ref, status="PENDING", duplicate=False)

        if fault == "readback_mismatch":
            rec = ErpReadback(
                erp_reference=ref,
                status="CONFIRMED",
                amount_paise=amount_paise + 100,
                currency=currency,
                payee_account_hmac=payee_account_hmac,
            )
            self._by_idempotency[key] = rec
            self._by_reference[(org_id, ref)] = rec
            return ErpSubmitResult(erp_reference=ref, status="CONFIRMED", duplicate=False)

        rec = ErpReadback(
            erp_reference=ref,
            status="CONFIRMED",
            amount_paise=amount_paise,
            currency=currency,
            payee_account_hmac=payee_account_hmac,
        )
        self._by_idempotency[key] = rec
        self._by_reference[(org_id, ref)] = rec
        return ErpSubmitResult(
            erp_reference=ref,
            status="CONFIRMED",
            duplicate=(fault == "duplicate_submit"),
        )

    async def read_payment(
        self,
        *,
        org_id: UUID,
        erp_reference: str | None = None,
        idempotency_key: str | None = None,
    ) -> ErpReadback | None:
        """Read back payment state from the simulated ERP by reference or idempotency key."""
        if erp_reference is not None:
            found = self._by_reference.get((org_id, erp_reference))
            if found is not None:
                return found
        if idempotency_key is not None:
            return self._by_idempotency.get((org_id, idempotency_key))
        return None
