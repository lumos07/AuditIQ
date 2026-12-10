"""Unit tests for the vendor knowledge base (load, save, get, update)."""

import pytest
import json
from pathlib import Path
from unittest.mock import patch, mock_open

from utils.vendor_kb import load_kb, save_kb, get_vendor_rules, save_vendor_rules


SAMPLE_GSTIN = "29GGGGG1314R9Z6"
SAMPLE_RULES = "1. Use 'Grand Total' label for total. 2. Shipping charged separately."


class TestLoadKb:
    def test_returns_empty_dict_when_file_missing(self, tmp_path):
        with patch("utils.vendor_kb.KB_FILE", str(tmp_path / "nonexistent.json")):
            result = load_kb()
        assert result == {}

    def test_returns_parsed_json_when_file_exists(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({SAMPLE_GSTIN: {"rules": SAMPLE_RULES}}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            result = load_kb()
        assert result[SAMPLE_GSTIN]["rules"] == SAMPLE_RULES

    def test_returns_empty_dict_on_corrupt_json(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text("{ not valid json }")
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            result = load_kb()
        assert result == {}


class TestSaveKb:
    def test_writes_json_to_file(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        data = {SAMPLE_GSTIN: {"rules": SAMPLE_RULES}}
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            save_kb(data)
        saved = json.loads(kb_file.read_text(encoding="utf-8"))
        assert saved[SAMPLE_GSTIN]["rules"] == SAMPLE_RULES

    def test_creates_parent_dirs_if_missing(self, tmp_path):
        kb_file = tmp_path / "nested" / "dir" / "profiles.json"
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            save_kb({})
        assert kb_file.exists()


class TestGetVendorRules:
    def test_returns_rules_for_known_gstin(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({SAMPLE_GSTIN: {"rules": SAMPLE_RULES}}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            result = get_vendor_rules(SAMPLE_GSTIN)
        assert result == SAMPLE_RULES

    def test_returns_empty_string_for_unknown_gstin(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            result = get_vendor_rules("UNKNOWN_GSTIN")
        assert result == ""


class TestSaveVendorRules:
    def test_creates_new_entry_for_unknown_vendor(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            save_vendor_rules(SAMPLE_GSTIN, SAMPLE_RULES)
            result = get_vendor_rules(SAMPLE_GSTIN)
        assert result == SAMPLE_RULES

    def test_overwrites_existing_entry(self, tmp_path):
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({SAMPLE_GSTIN: {"rules": "old rules"}}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            save_vendor_rules(SAMPLE_GSTIN, "new rules")
            result = get_vendor_rules(SAMPLE_GSTIN)
        assert result == "new rules"

    def test_preserves_other_vendors(self, tmp_path):
        other_gstin = "07AAKCC1645G1ZN"
        kb_file = tmp_path / "vendor_profiles.json"
        kb_file.write_text(json.dumps({other_gstin: {"rules": "keep me"}}))
        with patch("utils.vendor_kb.KB_FILE", str(kb_file)):
            save_vendor_rules(SAMPLE_GSTIN, SAMPLE_RULES)
            kb = load_kb()
        assert kb[other_gstin]["rules"] == "keep me"
