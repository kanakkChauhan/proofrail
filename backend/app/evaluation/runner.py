"""Run the extraction pipeline over the labelled fixtures and score it. Pure, no database."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.ai.gateway import GatewayError, ModelGateway
from app.domain.ai import ModelPrice
from app.domain.errors import ValidationError
from app.domain.extraction import HEADER_FIELDS
from app.domain.invoice import ValidationContext, validate_invoice
from app.domain.risk import assess_risk
from app.evaluation.fixtures import EVAL_CONTEXT, FIXTURES, EvalFixture, make_pages
from app.extraction.pipeline import extract_invoice


@dataclass(frozen=True)
class FixtureResult:
    """The scored outcome of one fixture."""

    fixture_id: str
    expected_tier: str
    tier: str | None
    missing_issues: tuple[str, ...]
    fields_correct: int
    fields_total: int
    unanchored: int
    reported: int
    cost_micro_usd: int
    error: str | None

    @property
    def tier_ok(self) -> bool:
        return self.error is None and self.tier == self.expected_tier

    @property
    def passed(self) -> bool:
        return self.tier_ok and not self.missing_issues


@dataclass(frozen=True)
class EvalReport:
    """All fixture results for one extractor."""

    label: str
    model_id: str
    results: tuple[FixtureResult, ...]

    @property
    def tier_accuracy(self) -> float:
        return sum(r.tier_ok for r in self.results) / len(self.results)

    @property
    def pass_rate(self) -> float:
        return sum(r.passed for r in self.results) / len(self.results)

    @property
    def field_accuracy(self) -> float:
        total = sum(r.fields_total for r in self.results)
        return sum(r.fields_correct for r in self.results) / total if total else 0.0

    @property
    def unanchored_rate(self) -> float:
        reported = sum(r.reported for r in self.results)
        return sum(r.unanchored for r in self.results) / reported if reported else 0.0

    @property
    def total_cost_micro_usd(self) -> int:
        return sum(r.cost_micro_usd for r in self.results)


def _failure(fixture: EvalFixture, error: str) -> FixtureResult:
    return FixtureResult(
        fixture.fixture_id,
        fixture.expected_tier,
        None,
        fixture.expected_issues,
        0,
        len(HEADER_FIELDS),
        0,
        0,
        0,
        error,
    )


async def _run_one(
    gateway: ModelGateway,
    fixture: EvalFixture,
    *,
    model_id: str,
    price: ModelPrice,
    ctx: ValidationContext,
    max_output_tokens: int,
) -> FixtureResult:
    try:
        outcome = await extract_invoice(
            gateway,
            model_id=model_id,
            price=price,
            pages=make_pages(fixture.lines),
            max_output_tokens=max_output_tokens,
        )
    except GatewayError as exc:
        return _failure(fixture, f"gateway_{exc.reason}")
    except ValidationError as exc:
        reason = exc.details.get("reason")
        return _failure(fixture, str(reason) if reason else "validation_error")
    issues = [*outcome.parse_issues, *validate_invoice(outcome.data, ctx)]
    risk = assess_risk(
        anchor_status=outcome.header_anchor_status(),
        issues=issues,
        duplicate=False,
    )
    codes = {issue.code for issue in issues}
    correct = sum(
        outcome.raw.header.get(name) == fixture.expected_header.get(name) for name in HEADER_FIELDS
    )
    return FixtureResult(
        fixture.fixture_id,
        fixture.expected_tier,
        risk.tier,
        tuple(c for c in fixture.expected_issues if c not in codes),
        correct,
        len(HEADER_FIELDS),
        len(outcome.unanchored()),
        len(outcome.fields),
        outcome.cost_micro_usd,
        None,
    )


async def evaluate(
    gateway: ModelGateway,
    *,
    label: str,
    model_id: str,
    price: ModelPrice,
    fixtures: Sequence[EvalFixture] = FIXTURES,
    ctx: ValidationContext = EVAL_CONTEXT,
    max_output_tokens: int = 2048,
    pause_seconds: float = 0.0,
) -> EvalReport:
    """Score `gateway` on every fixture; `pause_seconds` spaces calls for rate limits."""
    results: list[FixtureResult] = []
    for index, fixture in enumerate(fixtures):
        if index and pause_seconds > 0:
            await asyncio.sleep(pause_seconds)
        results.append(
            await _run_one(
                gateway,
                fixture,
                model_id=model_id,
                price=price,
                ctx=ctx,
                max_output_tokens=max_output_tokens,
            )
        )
    return EvalReport(label, model_id, tuple(results))


def render_markdown(report: EvalReport, on: date) -> str:
    """A reproducible, human-readable report."""
    lines = [
        f"# Extraction evaluation: {report.label}",
        "",
        f"- Date: {on.isoformat()}",
        f"- Model: `{report.model_id}`",
        f"- Fixtures: {len(report.results)} (synthetic, hand-labelled)",
        f"- Tier accuracy: {report.tier_accuracy:.0%}",
        f"- Fixture pass rate (tier and expected issues): {report.pass_rate:.0%}",
        f"- Header field accuracy: {report.field_accuracy:.1%}",
        f"- Unanchored value rate: {report.unanchored_rate:.1%}",
        f"- Total model cost: {report.total_cost_micro_usd} micro-USD",
        "",
        "| Fixture | Expected | Got | Missing issues | Fields | Result |",
        "|---|---|---|---|---|---|",
    ]
    for r in report.results:
        got = r.tier or f"error: {r.error}"
        missing = ", ".join(r.missing_issues) or "-"
        lines.append(
            f"| {r.fixture_id} | {r.expected_tier} | {got} | {missing} | "
            f"{r.fields_correct}/{r.fields_total} | {'pass' if r.passed else 'FAIL'} |"
        )
    return "\n".join(lines) + "\n"
