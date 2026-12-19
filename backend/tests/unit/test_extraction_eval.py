"""The offline baseline must score exactly as the labelled fixtures say."""

from datetime import date

from app.ai.rule_gateway import MODEL_ID, RuleBasedGateway
from app.domain.ai import ModelPrice
from app.evaluation.fixtures import FIXTURES
from app.evaluation.runner import evaluate, render_markdown

ZERO = ModelPrice(0, 0)


def test_fixture_ids_are_unique_and_cover_every_tier() -> None:
    ids = [f.fixture_id for f in FIXTURES]
    assert len(ids) == len(set(ids)) >= 10
    assert {f.expected_tier for f in FIXTURES} == {"AUTO", "REVIEW", "BLOCK"}


async def test_the_rule_based_baseline_passes_every_fixture() -> None:
    report = await evaluate(RuleBasedGateway(), label="baseline", model_id=MODEL_ID, price=ZERO)
    failed = [
        (r.fixture_id, r.tier, r.missing_issues, r.error) for r in report.results if not r.passed
    ]
    assert failed == []
    assert report.tier_accuracy == 1.0
    assert report.field_accuracy >= 0.95
    assert report.unanchored_rate == 0.0
    assert report.total_cost_micro_usd == 0


async def test_report_renders_a_table_row_per_fixture() -> None:
    report = await evaluate(RuleBasedGateway(), label="baseline", model_id=MODEL_ID, price=ZERO)
    text = render_markdown(report, date(2026, 12, 19))
    assert text.startswith("# Extraction evaluation: baseline")
    for fixture in FIXTURES:
        assert f"| {fixture.fixture_id} |" in text
