"""Unit tests for the HSN-to-GST rate validator."""

import json
import pytest
from unittest.mock import patch

# Minimal in-memory rate table used by all tests — avoids touching the real JSON file.
MOCK_RATES = {
    "8517": {"description": "Smartphones, telephones, routers", "rate": 18, "conditional": False},
    "0401": {"description": "Milk and cream, not concentrated", "rate": 0,  "conditional": False},
    "1006": {"description": "Rice",  "rate": 0, "conditional": True,  "note": "0% if unbranded; 5% if branded"},
    "7108": {"description": "Gold",  "rate": 3, "conditional": False},
    "8471": {"description": "Computers and laptops", "rate": 18, "conditional": False},
    "9993": {"description": "Human health and social care services", "rate": 0, "conditional": False},
}


@pytest.fixture(autouse=True)
def patch_rates(monkeypatch):
    """Replace the module-level cache with our minimal mock table for every test."""
    import utils.hsn_validator as mod
    monkeypatch.setattr(mod, "_RATES", MOCK_RATES)


from utils.hsn_validator import lookup_hsn, validate_item_rate


class TestLookupHsn:
    def test_exact_4digit_match(self):
        result = lookup_hsn("8517")
        assert result is not None
        assert result["description"] == "Smartphones, telephones, routers"

    def test_8digit_falls_back_to_4digit(self):
        result = lookup_hsn("85171210")
        assert result is not None
        assert result["matched_code"] == "8517"

    def test_6digit_falls_back_to_4digit(self):
        result = lookup_hsn("851712")
        assert result is not None
        assert result["matched_code"] == "8517"

    def test_unknown_hsn_returns_none(self):
        assert lookup_hsn("9999") is None

    def test_empty_string_returns_none(self):
        assert lookup_hsn("") is None

    def test_whitespace_stripped(self):
        result = lookup_hsn("  8517  ")
        assert result is not None

    def test_hsn_with_spaces_normalised(self):
        result = lookup_hsn("85 17")
        assert result is not None
        assert result["matched_code"] == "8517"


class TestValidateItemRateMatch:
    def test_correct_rate_returns_match(self):
        r = validate_item_rate("8517", 18.0)
        assert r["status"] == "MATCH"
        assert r["confidence"] == 1.0
        assert r["flag"] is None

    def test_zero_rate_on_milk_returns_match(self):
        r = validate_item_rate("0401", 0.0)
        assert r["status"] == "MATCH"

    def test_tolerance_half_percent_passes(self):
        r = validate_item_rate("8517", 18.4)
        assert r["status"] == "MATCH"

    def test_gold_3_percent_correct(self):
        r = validate_item_rate("7108", 3.0)
        assert r["status"] == "MATCH"
        assert r["confidence"] == 1.0


class TestValidateItemRateMismatch:
    def test_wrong_rate_returns_mismatch(self):
        r = validate_item_rate("8517", 5.0)
        assert r["status"] == "MISMATCH"
        assert r["confidence"] == 0.95
        assert "18%" in r["flag"]
        assert "5.0%" in r["flag"]

    def test_zero_rate_on_taxable_item_returns_mismatch(self):
        r = validate_item_rate("8517", 0.0)
        assert r["status"] == "MISMATCH"

    def test_mismatch_includes_hsn_in_flag(self):
        r = validate_item_rate("8517", 28.0)
        assert "8517" in r["flag"]

    def test_mismatch_includes_expected_rate_in_result(self):
        r = validate_item_rate("8517", 28.0)
        assert r["expected_rate"] == 18

    def test_mismatch_includes_billed_rate_in_result(self):
        r = validate_item_rate("8517", 28.0)
        assert r["billed_rate"] == 28.0


class TestValidateItemRateConditional:
    def test_conditional_matching_rate_returns_match_lower_confidence(self):
        r = validate_item_rate("1006", 0.0)
        assert r["status"] == "MATCH"
        assert r["confidence"] == 0.75  # lower because condition unverified

    def test_conditional_different_rate_returns_possible_mismatch(self):
        r = validate_item_rate("1006", 18.0)
        assert r["status"] == "POSSIBLE_MISMATCH"
        assert r["confidence"] == 0.65
        assert r["flag"] is not None

    def test_conditional_flag_includes_note(self):
        r = validate_item_rate("1006", 18.0)
        assert "0% if unbranded" in r["flag"] or "context" in r["flag"]


class TestValidateItemRateNotFound:
    def test_unknown_hsn_returns_not_found(self):
        r = validate_item_rate("9999", 18.0)
        assert r["status"] == "HSN_NOT_FOUND"
        assert r["expected_rate"] is None
        assert r["confidence"] == 0.0

    def test_not_found_flag_mentions_hsn(self):
        r = validate_item_rate("9999", 18.0)
        assert "9999" in r["flag"]

    def test_8digit_fallback_finds_parent(self):
        r = validate_item_rate("84710000", 18.0)
        assert r["status"] == "MATCH"
        assert r["expected_rate"] == 18
