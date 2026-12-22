"""Deterministic offline ModelGateway fakes for M7 testing and zero-spend local runs."""

import json
from collections.abc import Callable, Sequence
from typing import Any

from app.ai.gateway import StructuredRequest, StructuredResponse
from app.domain.ai import Usage

OFFLINE_AGENT_MODEL_ID = "fake-offline-agent-v1"


class ScriptedAgentGateway:
    """Offline ModelGateway returning scripted dicts or invoking a deterministic callback."""

    def __init__(
        self,
        *,
        responses: Sequence[dict[str, Any]] | None = None,
        handler: Callable[[StructuredRequest], dict[str, Any]] | None = None,
        model_id: str = OFFLINE_AGENT_MODEL_ID,
    ) -> None:
        if (responses is None) == (handler is None):
            raise ValueError("Provide exactly one of responses or handler.")
        self._responses = list(responses) if responses is not None else None
        self._handler = handler
        self._model_id = model_id
        self.call_count = 0
        self.purposes: list[str] = []

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        """Return next scripted JSON payload without network calls."""
        self.call_count += 1
        self.purposes.append(request.purpose)
        if self._handler is not None:
            data = self._handler(request)
        else:
            assert self._responses is not None
            if self.call_count > len(self._responses):
                raise IndexError("ScriptedAgentGateway ran out of responses.")
            data = self._responses[self.call_count - 1]
        in_toks = max(1, len(request.text) // 4)
        out_toks = max(1, len(json.dumps(data)) // 4)
        return StructuredResponse(
            data=data,
            usage=Usage(input_tokens=in_toks, output_tokens=out_toks),
            model_id=self._model_id,
            latency_ms=1,
            finish_reason="stop",
        )


def _default_offline_step(request: StructuredRequest) -> dict[str, Any]:
    state = json.loads(request.text)
    observations: list[dict[str, Any]] = list(state.get("observations", []))
    seen_tools = [str(obs.get("tool")) for obs in observations]
    epoch = int(state.get("evidence_epoch", 0))

    if "get_invoice_summary" not in seen_tools:
        return {"action": "tool_call", "tool_name": "get_invoice_summary", "args": {}}
    if "get_claims_and_evidence" not in seen_tools:
        return {"action": "tool_call", "tool_name": "get_claims_and_evidence", "args": {}}
    if "search_policy" not in seen_tools:
        return {
            "action": "tool_call",
            "tool_name": "search_policy",
            "args": {"query": "approval limit invoice threshold", "limit": 3},
        }

    grounded_claims: list[str] = []
    policy_refs: list[str] = []
    for obs in observations:
        if obs.get("tool") == "get_claims_and_evidence":
            for c in obs.get("output", {}).get("claims", []):
                if (
                    c.get("status") == "valid"
                    and c.get("anchor_status") == "anchored"
                    and c.get("evidence_epoch") == epoch
                ):
                    grounded_claims.append(str(c["claim_id"]))
        elif obs.get("tool") == "search_policy":
            for hit in obs.get("output", {}).get("citations", []):
                if hit.get("citation_ref"):
                    policy_refs.append(str(hit["citation_ref"]))

    if grounded_claims:
        return {
            "action": "propose",
            "proposal": {
                "proposal_type": "request_human_review",
                "summary": "Evidence collected; recommend human review before advancing.",
                "rationale": (
                    f"Verified {len(grounded_claims)} anchored claim(s) and "
                    f"{len(policy_refs)} active policy citation(s) for epoch {epoch}."
                ),
                "cited_claim_ids": grounded_claims[:5],
                "cited_policy_refs": policy_refs[:3],
                "payload_json": {"offline_model": True, "evidence_epoch": epoch},
            },
        }

    return {
        "action": "propose",
        "proposal": {
            "proposal_type": "request_missing_evidence",
            "summary": "No anchored claims found for current epoch; request supporting evidence.",
            "rationale": f"Found zero valid anchored claims for evidence_epoch {epoch}.",
            "cited_claim_ids": [],
            "cited_policy_refs": policy_refs[:3],
            "payload_json": {"offline_model": True, "evidence_epoch": epoch},
        },
    }


def build_default_offline_agent_gateway() -> ScriptedAgentGateway:
    """Return a zero-cost deterministic offline ModelGateway for M7 investigations."""
    return ScriptedAgentGateway(handler=_default_offline_step)
