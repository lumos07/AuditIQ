"""Run deterministic invoice checks and attach the report to the extraction."""

from pydantic import ValidationError

from models.invoice import Invoice
from models.state import PipelineState
from utils.invoice_validation import validate_invoice


def anomaly_detector_node(state: PipelineState) -> PipelineState:
    state.update_stage("Anomaly Detection")
    try:
        invoice = Invoice.model_validate(state.extracted_data)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        return state.add_error(f"Invalid invoice fields: {fields}")

    report = validate_invoice(invoice)
    state.extracted_data = invoice.model_dump(mode="json") | report.snapshot()
    summary = f"Invoice validation {report.status}: {report.error_count} error(s), {report.warning_count} warning(s)"
    if report.status == "PASSED":
        return state.add_message(summary)
    return state.add_warning(summary)
