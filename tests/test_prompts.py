"""Unit tests for prompt generation logic."""

import pytest
from models.prompts import generate_extraction_prompts


SAMPLE_TEXT = "INVOICE NO: 1234 SELLER: Saurav Kumar GSTIN: 29GGGGG1314R9Z6 TOTAL: 1180.00"


class TestGenerateExtractionPrompts:
    def test_returns_two_strings(self):
        system_p, user_p = generate_extraction_prompts(SAMPLE_TEXT)
        assert isinstance(system_p, str)
        assert isinstance(user_p, str)

    def test_user_prompt_contains_invoice_text(self):
        _, user_p = generate_extraction_prompts(SAMPLE_TEXT)
        assert SAMPLE_TEXT in user_p

    def test_raises_on_empty_text(self):
        with pytest.raises(ValueError):
            generate_extraction_prompts("")

    def test_raises_on_none_text(self):
        with pytest.raises((ValueError, TypeError)):
            generate_extraction_prompts(None)

    def test_system_prompt_is_non_empty(self):
        system_p, _ = generate_extraction_prompts(SAMPLE_TEXT)
        assert len(system_p.strip()) > 0

    def test_vendor_rules_injected_when_provided(self):
        rules = "1. Use Grand Total for total amount."
        _, user_p = generate_extraction_prompts(SAMPLE_TEXT, vendor_rules=rules)
        assert rules in user_p

    def test_no_vendor_rules_section_when_empty(self):
        _, user_p = generate_extraction_prompts(SAMPLE_TEXT, vendor_rules="")
        assert "VENDOR SPECIFIC RULES" not in user_p

    def test_vendor_rules_appear_before_invoice_text(self):
        rules = "UNIQUE_RULE_MARKER"
        _, user_p = generate_extraction_prompts(SAMPLE_TEXT, vendor_rules=rules)
        assert user_p.index(rules) < user_p.index(SAMPLE_TEXT)
