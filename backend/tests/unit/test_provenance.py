"""Evidence drafts are built defensively from a stored extraction result."""

from app.services.provenance import evidence_drafts


def field(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "field": "invoice_number",
        "raw": "INV-1",
        "status": "anchored",
        "page_no": 1,
        "box": [1.0, 2.0, 3.0, 4.0],
        "line_no": None,
    }
    base.update(overrides)
    return base


def test_an_anchored_field_keeps_its_page_and_box() -> None:
    (draft,) = evidence_drafts({"fields": [field()]})
    assert (draft.anchor_status, draft.page_no, draft.box) == ("anchored", 1, (1.0, 2.0, 3.0, 4.0))


def test_anchored_without_a_location_is_downgraded_to_unanchored() -> None:
    for broken in (field(box=None), field(page_no=None), field(box=[1, 2, 3]), field(page_no=0)):
        (draft,) = evidence_drafts({"fields": [broken]})
        assert (draft.anchor_status, draft.page_no, draft.box) == ("unanchored", None, None)


def test_unanchored_values_never_carry_a_location() -> None:
    (draft,) = evidence_drafts({"fields": [field(status="unanchored")]})
    assert (draft.page_no, draft.box) == (None, None)


def test_unknown_statuses_are_treated_as_unanchored() -> None:
    (draft,) = evidence_drafts({"fields": [field(status="trusted")]})
    assert draft.anchor_status == "unanchored"


def test_line_numbers_are_kept_for_line_fields() -> None:
    (draft,) = evidence_drafts({"fields": [field(field="qty", line_no=2)]})
    assert draft.line_no == 2


def test_junk_is_skipped_not_raised() -> None:
    junk = {"fields": [None, "x", {}, field(field=""), field(raw=""), field(raw=5), field()]}
    assert len(evidence_drafts(junk)) == 1
    cases: list[object] = [None, [], {"fields": "no"}, {"issues": []}]
    for result in cases:
        assert evidence_drafts(result) == []
