from decimal import Decimal

import pytest
from pydantic import ValidationError

from models.invoice import Invoice
from models.state import PipelineState
from nodes.anomaly_detector import anomaly_detector_node
from utils.invoice_validation import validate_invoice


def audit(**overrides):
    data = {
        "seller_gstin": "07AAKCC1645G1ZN",
        "subtotal": 100,
        "igst": 18,
        "total": 118,
        "items": [{"hsn": "8471", "quantity": 1, "unit_price": 100, "subtotal": 100, "tax_rate": 18}],
    }
    return validate_invoice(Invoice.model_validate(data | overrides))


def codes(result):
    return {finding.type for finding in result.anomalies}


def test_complete_invoice_passes():
    assert audit().status == "PASSED"


def test_missing_total_requires_review():
    result = audit(total=None)
    assert result.status == "NEEDS_REVIEW"
    assert "MISSING_AMOUNT" in codes(result)


def test_unexpected_zero_total_fails():
    result = audit(total=0)
    assert result.status == "FAILED"
    assert "MATH_MISMATCH" in codes(result)


def test_supported_zero_total_passes():
    item = {"hsn": "0101", "quantity": 1, "unit_price": 0, "subtotal": 0, "tax_rate": 0}
    assert audit(total=0, subtotal=0, igst=0, items=[item]).status == "PASSED"


@pytest.mark.parametrize(("total", "status"), [("119.00", "PASSED"), ("119.01", "FAILED")])
def test_invoice_total_tolerance_is_exact(total, status):
    assert audit(total=total).status == status


def test_wrong_line_subtotal_fails_even_when_invoice_total_matches():
    item = {"hsn": "8471", "quantity": 2, "unit_price": 100, "subtotal": 100, "tax_rate": 18}
    result = audit(items=[item])
    assert result.status == "FAILED"
    assert "LINE_SUBTOTAL_MISMATCH" in codes(result)


def test_line_subtotals_must_reconcile_with_invoice_subtotal():
    item = {"hsn": "8471", "quantity": 1, "unit_price": 80, "subtotal": 80, "tax_rate": 18}
    result = audit(items=[item])
    assert result.status == "FAILED"
    assert "SUBTOTAL_MISMATCH" in codes(result)


def test_explicit_adjustments_and_fractional_quantity_reconcile():
    item = {
        "hsn": "8471", "quantity": "1.25", "unit_price": "80.00",
        "discount": "10.00", "subtotal": "90.00", "tax_rate": 18,
    }
    assert audit(
        items=[item], discount=1, charges=11, rounding="-0.25", total="117.75",
    ).status == "PASSED"


def test_mixed_rates_with_no_line_evidence_require_review():
    items = [
        {"hsn": hsn, "quantity": 1, "unit_price": 100, "subtotal": 100}
        for hsn in ("0101", "8471")
    ]
    result = audit(subtotal=200, total=218, items=items)
    assert result.status == "NEEDS_REVIEW"
    assert codes(result) == {"LINE_GST_RATE_UNVERIFIED"}


def test_mixed_rates_can_be_derived_from_line_gst_amounts():
    items = [
        {"hsn": hsn, "quantity": 1, "unit_price": 100, "subtotal": 100, "gst_amount": amount}
        for hsn, amount in (("0101", 0), ("8471", 18))
    ]
    assert audit(subtotal=200, total=218, items=items).status == "PASSED"


@pytest.mark.parametrize(("hsn", "code"), [
    ("00000000", "HSN_UNVERIFIED"),
    ("84719999", "HSN_RATE_UNVERIFIED"),
    ("0202", "HSN_RATE_UNVERIFIED"),
])
def test_unverified_hsn_reference_requires_review(hsn, code):
    item = {"hsn": hsn, "quantity": 1, "unit_price": 100, "subtotal": 100, "tax_rate": 18}
    result = audit(items=[item])
    assert result.status == "NEEDS_REVIEW"
    assert code in codes(result)


def test_exact_rate_mismatch_fails():
    item = {"hsn": "8471", "quantity": 1, "unit_price": 100, "subtotal": 100, "tax_rate": 5}
    assert "HSN_RATE_MISMATCH" in codes(audit(items=[item]))


def test_invalid_gstin_requires_review():
    result = audit(seller_gstin="bad")
    assert result.status == "NEEDS_REVIEW"
    assert "INVALID_GSTIN" in codes(result)


@pytest.mark.parametrize("value", ["unreadable", float("nan"), float("inf"), True])
def test_malformed_numbers_are_rejected_by_schema_and_node(value):
    with pytest.raises(ValidationError):
        Invoice.model_validate({"subtotal": value})
    state = anomaly_detector_node(PipelineState(extracted_data={"subtotal": value}))
    assert state.status == "FAILED"
    assert "subtotal" in state.logging.errors[-1]


def test_decimal_values_and_zero_survive_the_wire_contract():
    invoice = Invoice.model_validate({"total": "118.01", "items": [{"quantity": "1.125", "tax_rate": "0"}]})
    assert invoice.total == Decimal("118.01")
    assert invoice.items[0].quantity == Decimal("1.125")
    assert invoice.model_dump(mode="json")["items"][0]["tax_rate"] == 0


def test_empty_extraction_is_reported_and_never_passes():
    state = anomaly_detector_node(PipelineState(extracted_data={}))
    assert state.extracted_data["validation"]["status"] == "NEEDS_REVIEW"
    assert {finding["type"] for finding in state.extracted_data["anomalies"]} == {
        "MISSING_AMOUNT", "MISSING_ITEMS",
    }


def test_stated_gst_rate_and_stated_gst_amount_must_agree():
    item = {
        "hsn": "8471", "quantity": 1, "unit_price": 100, "subtotal": 100,
        "gst_amount": 5, "tax_rate": 18,
    }
    assert "LINE_GST_AMOUNT_MISMATCH" in codes(audit(items=[item]))
