"""Unit tests for profile_builder_node — focused on the anomaly-gate behaviour."""

import pytest
from unittest.mock import patch, MagicMock

from models.state import PipelineState, DocumentInfo
from nodes.profile_builder import profile_builder_node


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

_GSTIN = "07AAKCC1645G1ZN"

def _make_state(
    is_new_vendor: bool = True,
    validation_status: str = "PASSED",
    error_count: int = 0,
    warning_count: int = 0,
    pipeline_failed: bool = False,
) -> PipelineState:
    state = PipelineState(document_info=DocumentInfo(file_path="x.pdf", filename="x.pdf"))
    state.is_new_vendor = is_new_vendor
    state.logging.debug_info["detected_seller_gstin"] = _GSTIN
    state.text_content.raw_text = "raw invoice text"
    state.extracted_data = {
        "seller_gstin": _GSTIN,
        "total": 1180.0,
        "validation": {
            "status": validation_status,
            "error_count": error_count,
            "warning_count": warning_count,
        },
        "anomalies": [],
    }
    if pipeline_failed:
        state.processing_control.status = "FAILED"
    return state


def _mock_profile(rules: str = "Rule 1. Rule 2."):
    """Patch generate_and_save_profile so no real Gemini/FS calls are made."""
    return patch(
        "nodes.profile_builder.generate_and_save_profile",
        return_value=rules,
    )


# ─────────────────────────────────────────────────────────────
# Anomaly gate: ERRORS block the KB update
# ─────────────────────────────────────────────────────────────

class TestAnomalyGate:
    def test_errors_block_kb_update(self):
        """validation FAILED (errors present) must not touch the KB."""
        state = _make_state(validation_status="FAILED", error_count=1)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()

    def test_errors_add_skip_message(self):
        state = _make_state(validation_status="FAILED", error_count=2)
        with _mock_profile():
            result = profile_builder_node(state)
        msgs = " ".join(result.logging.messages)
        assert "knowledge base" in msgs.lower() or "skipped" in msgs.lower()

    def test_warnings_only_allow_kb_update(self):
        """validation PASSED with warnings is still PASSED → KB should update."""
        state = _make_state(validation_status="PASSED", warning_count=1)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_called_once()

    def test_clean_pass_allows_kb_update(self):
        state = _make_state(validation_status="PASSED", error_count=0)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_called_once()

    def test_missing_validation_key_blocks_kb_update(self):
        """A profile needs a completed validation report."""
        state = _make_state()
        state.extracted_data.pop("validation")
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()

    def test_needs_review_blocks_kb_update(self):
        state = _make_state(validation_status="NEEDS_REVIEW", warning_count=1)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()



# ─────────────────────────────────────────────────────────────
# Pre-existing guards (unrelated to anomaly gate)
# ─────────────────────────────────────────────────────────────

class TestExistingGuards:
    def test_known_vendor_skips_entirely(self):
        state = _make_state(is_new_vendor=False)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()

    def test_pipeline_failed_skips_entirely(self):
        state = _make_state(pipeline_failed=True)
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()

    def test_no_extracted_data_skips(self):
        state = _make_state()
        state.extracted_data = {}
        with _mock_profile() as mock_fn:
            profile_builder_node(state)
        mock_fn.assert_not_called()
