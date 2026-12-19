"""The gateway factory refuses real calls unless every opt-in is present."""

import pytest
from pydantic import SecretStr

from app.ai.factory import build_gateway
from app.ai.gemini_gateway import GeminiGateway
from app.ai.rule_gateway import RuleBasedGateway
from app.config import Settings


def test_default_is_the_offline_rule_based_gateway() -> None:
    assert isinstance(build_gateway(Settings()), RuleBasedGateway)


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"ai_real_calls_enabled": True},
        {"ai_real_calls_enabled": True, "gemini_api_key": SecretStr("k")},
        {"ai_real_calls_enabled": True, "ai_allow_provider_data_use": True},
        {"gemini_api_key": SecretStr("k"), "ai_allow_provider_data_use": True},
    ],
)
def test_gemini_needs_all_three_opt_ins(overrides: dict[str, object]) -> None:
    with pytest.raises(RuntimeError):
        build_gateway(Settings(ai_gateway="gemini", **overrides))  # type: ignore[arg-type]


async def test_gemini_is_built_when_fully_opted_in() -> None:
    gateway = build_gateway(
        Settings(
            ai_gateway="gemini",
            ai_real_calls_enabled=True,
            gemini_api_key=SecretStr("k"),
            ai_allow_provider_data_use=True,
        )
    )
    assert isinstance(gateway, GeminiGateway)
    await gateway.aclose()
