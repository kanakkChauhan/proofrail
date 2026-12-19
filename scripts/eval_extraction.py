"""Score an extractor on the synthetic fixtures and write a markdown report.

  make eval-extraction                                  # offline baseline, free
  GEMINI_API_KEY=... EVAL_ACK_PROVIDER_DATA_USE=yes \\
    python scripts/eval_extraction.py --gateway gemini --model gemini-3.5-flash

Only synthetic fixtures are ever sent. The Gemini run needs a key and the explicit
acknowledgement that free-tier content may be used by the provider.
"""

import argparse
import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import httpx

from app.ai.gateway import ModelGateway
from app.ai.gemini_gateway import GeminiGateway
from app.ai.rule_gateway import MODEL_ID, RuleBasedGateway
from app.domain.ai import ModelPrice
from app.evaluation.runner import evaluate, render_markdown


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway", choices=["rule_based", "gemini"], default="rule_based")
    parser.add_argument("--model", default="gemini-3.5-flash")
    parser.add_argument("--pause", type=float, default=6.0, help="seconds between Gemini calls")
    args = parser.parse_args()

    gateway: ModelGateway
    client: httpx.AsyncClient | None = None
    if args.gateway == "rule_based":
        gateway, model_id, pause = RuleBasedGateway(), MODEL_ID, 0.0
    else:
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key or os.environ.get("EVAL_ACK_PROVIDER_DATA_USE") != "yes":
            raise SystemExit("Set GEMINI_API_KEY and EVAL_ACK_PROVIDER_DATA_USE=yes (synthetic data only).")
        client = httpx.AsyncClient(timeout=60.0)
        gateway, model_id, pause = GeminiGateway(client, api_key=key), args.model, args.pause
    try:
        report = await evaluate(
            gateway,
            label=args.gateway,
            model_id=model_id,
            price=ModelPrice(0, 0),  # prices UNVERIFIED; free tier is free of charge
            pause_seconds=pause,
        )
    finally:
        if client is not None:
            await client.aclose()
    text = render_markdown(report, datetime.now(UTC).date())
    out = Path(__file__).resolve().parents[1] / "docs" / "evaluation"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"extraction-{args.gateway}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"written {path}")


if __name__ == "__main__":
    asyncio.run(main())
