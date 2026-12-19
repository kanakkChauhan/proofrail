"""Choose the model gateway from settings."""

from app.ai.gateway import ModelGateway
from app.ai.rule_gateway import RuleBasedGateway
from app.config import Settings


def build_gateway(settings: Settings) -> ModelGateway:
    """Return the configured gateway. The Gemini adapter arrives in M3-F."""
    if settings.ai_gateway == "rule_based":
        return RuleBasedGateway()
    raise RuntimeError("The Gemini gateway is not implemented yet (M3-F).")
