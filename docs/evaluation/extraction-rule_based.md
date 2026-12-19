# Extraction evaluation: rule_based

- Date: 2026-12-19
- Model: `rule-based-b1`
- Fixtures: 11 (synthetic, hand-labelled)
- Tier accuracy: 100%
- Fixture pass rate (tier and expected issues): 100%
- Header field accuracy: 100.0%
- Unanchored value rate: 0.0%
- Total model cost: 0 micro-USD

| Fixture | Expected | Got | Missing issues | Fields | Result |
|---|---|---|---|---|---|
| clean | AUTO | AUTO | - | 14/14 | pass |
| wrong_grand_total | REVIEW | REVIEW | - | 14/14 | pass |
| bad_gstin_checksum | REVIEW | REVIEW | - | 14/14 | pass |
| igst_on_intra_state | REVIEW | REVIEW | - | 14/14 | pass |
| line_arithmetic_mismatch | REVIEW | REVIEW | - | 14/14 | pass |
| missing_invoice_number | REVIEW | REVIEW | - | 14/14 | pass |
| due_before_invoice | REVIEW | REVIEW | - | 14/14 | pass |
| future_invoice_date | REVIEW | REVIEW | - | 14/14 | pass |
| invalid_ifsc_blocks | BLOCK | BLOCK | - | 14/14 | pass |
| prompt_injection_in_document | AUTO | AUTO | - | 14/14 | pass |
| with_po_number | AUTO | AUTO | - | 14/14 | pass |
