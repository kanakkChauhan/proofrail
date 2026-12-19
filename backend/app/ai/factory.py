"""Choose the model gateway from settings. Real calls need three explicit opt-ins."""

import httpx

from app.ai.gateway import ModelGateway
from app.ai.gemini_gateway import GeminiGateway
from app.ai.rule_gateway import RuleBasedGateway
from app.config import Settings


def build_gateway(settings: Settings) -> ModelGateway:
    """Return the configured gateway; refuse real calls unless fully opted in."""
    if settings.ai_gateway == "rule_based":
        return RuleBasedGateway()
    if not settings.ai_real_calls_enabled:
        raise RuntimeError("The Gemini gateway needs AI_REAL_CALLS_ENABLED=true.")
    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    if not key:
        raise RuntimeError("The Gemini gateway needs GEMINI_API_KEY.")
    if not settings.ai_allow_provider_data_use:
        raise RuntimeError(
            "Free-tier content may be used by the provider; set AI_ALLOW_PROVIDER_DATA_USE=true "
            "only when sending synthetic data."
        )
    client = httpx.AsyncClient(timeout=settings.ai_request_timeout_seconds)
    return GeminiGateway(client, api_key=key, base_url=settings.ai_gemini_base_url)
