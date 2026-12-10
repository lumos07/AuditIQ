"""Unit tests for PO extraction and matching prompt generators."""

import json
import pytest
from models.po_prompts import (
    generate_po_extraction_prompts,
    generate_matching_prompts,
    PO_EXTRACTION_SYSTEM,
    MATCHING_SYSTEM,
)


# ─────────────────────────────────────────────────────────────
# generate_po_extraction_prompts
# ─────────────────────────────────────────────────────────────

class TestGeneratePoExtractionPrompts:
    def test_returns_two_strings(self):
        system, user = generate_po_extraction_prompts("PO text here")
        assert isinstance(system, str)
        assert isinstance(user, str)

    def test_system_prompt_is_constant(self):
        system, _ = generate_po_extraction_prompts("Any PO text")
        assert system == PO_EXTRACTION_SYSTEM

    def test_po_text_injected_into_user_prompt(self):
        text = "PO-2024-001 — 5 units of Widget A at ₹100 each"
        _, user = generate_po_extraction_prompts(text)
        assert text in user

    def test_placeholder_not_present_in_output(self):
        _, user = generate_po_extraction_prompts("some PO text")
        assert "PO_TEXT_PLACEHOLDER" not in user

    def test_empty_string_raises_value_error(self):
        with pytest.raises(ValueError):
            generate_po_extraction_prompts("")

    def test_whitespace_only_raises_value_error(self):
        with pytest.raises(ValueError):
            generate_po_extraction_prompts("   \n  ")

    def test_system_prompt_mentions_purchase_order(self):
        system, _ = generate_po_extraction_prompts("PO text")
        assert "Purchase Order" in system or "purchase order" in system.lower()

    def test_user_prompt_contains_json_structure_hint(self):
        _, user = generate_po_extraction_prompts("PO text")
        assert "po_number" in user
        assert "quantity_ordered" in user
        assert "unit_price" in user


# ─────────────────────────────────────────────────────────────
# generate_matching_prompts
# ─────────────────────────────────────────────────────────────

SAMPLE_PO = {
    "po_number": "PO-2024-001",
    "vendor_gstin": "07AAKCC1645G1ZN",
    "items": [{"description": "HP LaserJet", "quantity_ordered": 5, "unit_price": 15000.0}],
    "total": 88500.0,
}

SAMPLE_INVOICE = {
    "seller_gstin": "07AAKCC1645G1ZN",
    "gstin": "29AAKCC1645G1ZN",
    "items": [{"description": "HP Printer M404n", "quantity": 5, "unit_price": 15000.0}],
    "total": 88500.0,
}


class TestGenerateMatchingPrompts:
    def test_returns_two_strings(self):
        system, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert isinstance(system, str)
        assert isinstance(user, str)

    def test_system_prompt_is_constant(self):
        system, _ = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert system == MATCHING_SYSTEM

    def test_po_data_serialised_into_user_prompt(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert "PO-2024-001" in user

    def test_invoice_data_serialised_into_user_prompt(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert "HP Printer M404n" in user

    def test_placeholders_not_present_in_output(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert "PO_JSON_PLACEHOLDER" not in user
        assert "INVOICE_JSON_PLACEHOLDER" not in user

    def test_vendor_gstin_present_in_both_blocks(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert user.count("07AAKCC1645G1ZN") >= 2

    def test_valid_json_embedded_in_prompt(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        # The PO JSON block should be parseable in isolation
        po_section = json.dumps(SAMPLE_PO, ensure_ascii=False, indent=2)
        assert po_section in user

    def test_system_prompt_mentions_ap_matching(self):
        system, _ = generate_matching_prompts({}, {})
        assert "purchase orders and invoices" in system.lower()

    def test_user_prompt_requests_only_index_pairs(self):
        _, user = generate_matching_prompts(SAMPLE_PO, SAMPLE_INVOICE)
        assert '{"pairs": [{"invoice_index": 1, "po_index": 0}]}' in user
        assert "recommendation" not in user

    def test_empty_dicts_do_not_raise(self):
        system, user = generate_matching_prompts({}, {})
        assert isinstance(user, str)
