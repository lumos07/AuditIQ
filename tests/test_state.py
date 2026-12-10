"""Unit tests for PipelineState model and its helper methods."""

import pytest
from models.state import (
    PipelineState,
    DocumentInfo,
    TextContent,
    ProcessingControl,
    ProcessingMetrics,
    QualityMetrics,
    LoggingData,
)


@pytest.fixture
def fresh_state():
    return PipelineState(
        document_info=DocumentInfo(file_path="/tmp/test.pdf", filename="test.pdf")
    )


class TestPipelineStateDefaults:
    def test_default_status_is_processing(self, fresh_state):
        assert fresh_state.processing_control.status == "PROCESSING"

    def test_default_stage_is_ingestion(self, fresh_state):
        assert fresh_state.processing_control.processing_stage == "ingestion"

    def test_metrics_start_at_zero(self, fresh_state):
        assert fresh_state.metrics.tokens_used == 0
        assert fresh_state.metrics.processing_time == 0.0
        assert fresh_state.metrics.cost_estimate is None

    def test_quality_scores_start_at_zero(self, fresh_state):
        assert fresh_state.quality.confidence_score == 0.0
        assert fresh_state.quality.completeness_score == 0.0

    def test_logging_lists_start_empty(self, fresh_state):
        assert fresh_state.logging.messages == []
        assert fresh_state.logging.errors == []
        assert fresh_state.logging.warnings == []

    def test_extracted_data_starts_empty(self, fresh_state):
        assert fresh_state.extracted_data == {}


class TestPipelineStateProperties:
    def test_status_property_delegates_to_processing_control(self, fresh_state):
        fresh_state.processing_control.status = "COMPLETED"
        assert fresh_state.status == "COMPLETED"

    def test_processing_stage_property(self, fresh_state):
        fresh_state.processing_control.processing_stage = "Extraction"
        assert fresh_state.processing_stage == "Extraction"

    def test_confidence_score_property(self, fresh_state):
        fresh_state.quality.confidence_score = 0.95
        assert fresh_state.confidence_score == 0.95

    def test_completeness_score_property(self, fresh_state):
        fresh_state.quality.completeness_score = 0.80
        assert fresh_state.completeness_score == 0.80


class TestPipelineStateMutationMethods:
    def test_update_stage_sets_stage(self, fresh_state):
        result = fresh_state.update_stage("Extraction")
        assert result.processing_control.processing_stage == "Extraction"

    def test_update_stage_appends_message(self, fresh_state):
        fresh_state.update_stage("Extraction")
        assert any("Extraction" in m for m in fresh_state.logging.messages)

    def test_add_message_appends_to_list(self, fresh_state):
        fresh_state.add_message("Hello")
        assert any("Hello" in m for m in fresh_state.logging.messages)

    def test_add_message_includes_timestamp(self, fresh_state):
        fresh_state.add_message("Timestamped")
        assert any("[" in m for m in fresh_state.logging.messages)

    def test_add_error_sets_status_failed(self, fresh_state):
        fresh_state.add_error("Something broke")
        assert fresh_state.processing_control.status == "FAILED"

    def test_add_error_records_error(self, fresh_state):
        fresh_state.add_error("Something broke")
        assert any("Something broke" in e for e in fresh_state.logging.errors)

    def test_add_warning_does_not_fail_status(self, fresh_state):
        fresh_state.add_warning("Minor issue")
        assert fresh_state.processing_control.status == "PROCESSING"

    def test_add_warning_records_warning(self, fresh_state):
        fresh_state.add_warning("Minor issue")
        assert any("Minor issue" in w for w in fresh_state.logging.warnings)

    def test_update_metrics_accumulates_tokens(self, fresh_state):
        fresh_state.update_metrics(tokens=500)
        fresh_state.update_metrics(tokens=300)
        assert fresh_state.metrics.tokens_used == 800

    def test_update_metrics_accumulates_time(self, fresh_state):
        fresh_state.update_metrics(time_delta=1.5)
        fresh_state.update_metrics(time_delta=0.5)
        assert fresh_state.metrics.processing_time == pytest.approx(2.0)

    def test_token_count_does_not_infer_billing(self, fresh_state):
        fresh_state.update_metrics(tokens=1000)
        assert fresh_state.metrics.cost_estimate is None

    def test_update_debug_info_writes_to_logging(self, fresh_state):
        fresh_state.update_debug_info({"key": "value"})
        assert fresh_state.logging.debug_info["key"] == "value"

    def test_update_debug_info_merges_keys(self, fresh_state):
        fresh_state.update_debug_info({"a": 1})
        fresh_state.update_debug_info({"b": 2})
        assert fresh_state.logging.debug_info["a"] == 1
        assert fresh_state.logging.debug_info["b"] == 2


class TestQualityMetricsValidation:
    def test_confidence_score_clamped_at_one(self):
        with pytest.raises(Exception):
            QualityMetrics(confidence_score=1.5)

    def test_completeness_score_clamped_below_zero(self):
        with pytest.raises(Exception):
            QualityMetrics(completeness_score=-0.1)
