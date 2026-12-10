"""Unit tests for GSTIN detection and vendor routing logic."""

import re
import pytest

GSTIN_PATTERN = r'\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z0-9]{1}Z[A-Z0-9]{1}\b'


def find_gstins(text: str) -> list:
    return re.findall(GSTIN_PATTERN, text[:5000].upper())


class TestGstinRegex:
    def test_valid_gstin_detected(self):
        text = "Seller GSTIN: 29GGGGG1314R9Z6"
        assert find_gstins(text) == ["29GGGGG1314R9Z6"]

    def test_multiple_gstins_detected(self):
        text = "Seller: 29GGGGG1314R9Z6  Buyer: 07AAKCC1645G1ZN"
        matches = find_gstins(text)
        assert len(matches) == 2

    def test_invalid_gstin_not_detected(self):
        text = "TAX ID: 123456789"
        assert find_gstins(text) == []

    def test_gstin_with_wrong_length_not_detected(self):
        text = "GSTIN: 29GGGG1314R9Z6"  # only 4 uppercase letters, needs 5
        assert find_gstins(text) == []

    def test_text_without_gstin_returns_empty(self):
        text = "No tax numbers in this invoice at all."
        assert find_gstins(text) == []

    def test_gstin_extraction_case_insensitive(self):
        text = "gstin: 29ggggg1314r9z6"
        assert find_gstins(text) == ["29GGGGG1314R9Z6"]
