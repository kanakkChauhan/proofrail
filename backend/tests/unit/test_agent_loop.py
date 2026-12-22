"""Unit tests for M7 bounded agent loop, transaction-free model calls, and budget caps."""

from typing import Any

from app.agent.fake_gateway import ScriptedAgentGateway, build_default_offline_agent_gateway
from app.agent.loop import StepRecord, run_agent_loop
from app.ai.gateway import GatewayError, StructuredRequest, StructuredResponse
from app.domain.ai import ModelPrice


class _InMemoryStore:
    def __init__(self, tool_data: dict[str, dict[str, Any]]) -> None:
        self._tool_data = tool_data
        self.tx_open = False
        self.steps: list[StepRecord] = []
        self.called_tools: list[str] = []

    async def execute_read_tool(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.tx_open = True
        self.called_tools.append(tool_name)
        out = self._tool_data.get(tool_name, {})
        self.tx_open = False
        return out

    async def record_step(self, step: StepRecord) -> None:
        self.tx_open = True
        self.steps.append(step)
        self.tx_open = False


class _TxCheckingGateway:
    def __init__(self, inner: ScriptedAgentGateway, store: _InMemoryStore) -> None:
        self._inner = inner
        self._store = store

    async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
        assert self._store.tx_open is False
        return await self._inner.generate_structured(request)


async def test_offline_agent_runs_with_no_open_tx_and_grounds_citations() -> None:
    store = _InMemoryStore(
        {
            "get_invoice_summary": {"found": True, "grand_total_paise": 100_000},
            "get_claims_and_evidence": {
                "claims": [
                    {
                        "claim_id": "claim-abc",
                        "status": "valid",
                        "anchor_status": "anchored",
                        "evidence_epoch": 3,
                    }
                ]
            },
            "search_policy": {"citations": [{"citation_ref": "AP-POL v1 §1 (Approval Limits)"}]},
        }
    )
    gw = _TxCheckingGateway(build_default_offline_agent_gateway(), store)
    outcome = await run_agent_loop(
        invoice_id="inv-1",
        evidence_epoch=3,
        gateway=gw,
        store=store,
    )
    assert outcome.status == "completed"
    assert outcome.proposal is not None
    assert outcome.citation_check is not None
    assert outcome.citation_check.grounded is True
    assert outcome.proposal.cited_claim_ids == ("claim-abc",)
    assert outcome.proposal.cited_policy_refs == ("AP-POL v1 §1 (Approval Limits)",)
    assert store.called_tools == ["get_invoice_summary", "get_claims_and_evidence", "search_policy"]


async def test_blocks_disallowed_tool_and_handles_prompt_injection_data() -> None:
    store = _InMemoryStore({})
    gw = ScriptedAgentGateway(
        responses=[
            {"action": "tool_call", "tool_name": "approve_invoice", "args": {}},
        ]
    )
    outcome = await run_agent_loop(invoice_id="inv-1", evidence_epoch=1, gateway=gw, store=store)
    assert outcome.status == "failed"
    assert outcome.error_code == "TOOL_NOT_ALLOWED"
    assert store.called_tools == []
    assert store.steps[0].step_type == "refusal"


async def test_budget_cap_and_max_steps_and_gateway_error() -> None:
    store = _InMemoryStore({})
    # Non-zero price exceeding tiny cap blocks before calling model
    gw_budget = ScriptedAgentGateway(responses=[{"action": "propose", "proposal": {}}])
    out_budget = await run_agent_loop(
        invoice_id="inv-1",
        evidence_epoch=1,
        gateway=gw_budget,
        store=store,
        price=ModelPrice(1_000_000, 1_000_000),
        budget_cap_micro_usd=10,
    )
    assert out_budget.status == "budget_exceeded"
    assert gw_budget.call_count == 0

    # Max steps exhaustion
    gw_loop = ScriptedAgentGateway(
        responses=[
            {"action": "tool_call", "tool_name": "get_invoice_summary", "args": {}},
            {"action": "tool_call", "tool_name": "get_invoice_summary", "args": {}},
        ]
    )
    out_max = await run_agent_loop(
        invoice_id="inv-1",
        evidence_epoch=1,
        gateway=gw_loop,
        store=store,
        max_steps=2,
    )
    assert out_max.status == "failed"
    assert out_max.error_code == "MAX_STEPS_EXCEEDED"

    # Gateway error handled cleanly
    class _FailingGateway:
        async def generate_structured(self, request: StructuredRequest) -> StructuredResponse:
            raise GatewayError("timeout", retryable=True)

    out_err = await run_agent_loop(
        invoice_id="inv-1",
        evidence_epoch=1,
        gateway=_FailingGateway(),
        store=store,
    )
    assert out_err.status == "failed"
    assert out_err.error_code == "GATEWAY_ERROR"
