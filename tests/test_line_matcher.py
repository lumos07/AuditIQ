"""Exercise deterministic decisions and the advisory model at the node entry point."""

import json
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

import pytest

from models.matching_state import MatchingState
from nodes.line_matcher import line_matcher_node
from utils.gemini import Generation


def documents():
    po = {
        "po_number": "PO-42", "vendor_gstin": "07AAKCC1645G1ZN", "buyer_gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": 500, "total": 500,
        "items": [{"description": "Widget A", "sku": "A42", "unit": "pcs", "quantity_ordered": 5, "unit_price": 100}],
    }
    invoice = {
        "po_number": "po-42", "seller_gstin": "07AAKCC1645G1ZN", "gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": 500, "total": 500,
        "items": [{"description": "Widget A", "sku": "A42", "unit": "pieces", "quantity": 5, "unit_price": 100, "subtotal": 500}],
    }
    return po, invoice


def verdict(po, invoice):
    result = line_matcher_node(MatchingState(po_data=po, invoice_data=invoice))
    assert result.status == "COMPLETED"
    return result.matching_result


def flag_codes(result):
    return {flag["code"] for flag in result["flags"]}


def update_line(invoice, **changes):
    item = invoice["items"][0]
    item.update(changes)
    item["subtotal"] = str(Decimal(str(item["unit_price"])) * Decimal(str(item["quantity"])))
    invoice["subtotal"] = invoice["total"] = item["subtotal"]


def test_exact_sku_approves_without_model_and_normalizes_units():
    po, invoice = documents()
    invoice["items"][0]["description"] = "Different description of Widget A"
    with patch("nodes.line_matcher.generate") as model:
        result = verdict(po, invoice)
    model.assert_not_called()
    assert result["recommendation"] == "APPROVE"
    assert result["flags"] == []
    assert result["line_coverage"] == {"verified": 1, "invoice_lines": 1}


def test_unique_description_matches_when_sku_is_missing():
    po, invoice = documents()
    del invoice["items"][0]["sku"]
    invoice["items"][0]["description"] = " widget   a "
    assert verdict(po, invoice)["recommendation"] == "APPROVE"


@pytest.mark.parametrize(("price", "expected"), [
    ("102", "APPROVE"), ("102.01", "HOLD_FOR_REVIEW"), ("105", "HOLD_FOR_REVIEW"),
    ("105.01", "REJECT"), ("94.99", "REJECT"),
])
def test_price_tolerance_boundaries(price, expected):
    po, invoice = documents()
    update_line(invoice, unit_price=price)
    assert verdict(po, invoice)["recommendation"] == expected


@pytest.mark.parametrize(("quantities", "expected", "quantity_status"), [
    ([2, 3], "APPROVE", "MATCH"), ([2, 2], "HOLD_FOR_REVIEW", "PARTIAL"), ([3, 3], "REJECT", "OVERBILL"),
])
def test_split_lines_share_the_po_quantity_limit(quantities, expected, quantity_status):
    po, invoice = documents()
    item = invoice["items"][0]
    invoice["items"] = [dict(item, quantity=qty, subtotal=qty * 100) for qty in quantities]
    invoice["subtotal"] = invoice["total"] = sum(quantities) * 100
    result = verdict(po, invoice)
    assert result["recommendation"] == expected
    assert len(result["line_items"]) == len(quantities)
    assert all(line["quantity"]["status"] == quantity_status for line in result["line_items"])
    assert result["line_items"][0]["quantity"]["total_billed_against_po_line"] == sum(quantities)


def test_quantity_and_price_convert_to_po_unit_together():
    po, invoice = documents()
    po["items"][0]["unit"] = "kg"
    update_line(invoice, quantity=5000, unit_price="0.10", unit="g")
    result = verdict(po, invoice)
    assert result["recommendation"] == "APPROVE"
    assert result["line_items"][0]["unit_price"]["invoice_price"] == 100
    assert result["line_items"][0]["quantity"]["invoice_billed"] == 5


@pytest.mark.parametrize("unit", [None, "box"])
def test_uncertain_units_are_held_without_comparing_quantities_or_prices(unit):
    po, invoice = documents()
    invoice["items"][0]["unit"] = unit
    result = verdict(po, invoice)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert {"PRICE_UNVERIFIED", "QUANTITY_UNVERIFIED"} <= flag_codes(result)


def test_unapproved_product_code_rejected_even_if_gemini_suggests_it():
    po, invoice = documents()
    invoice["items"][0]["sku"] = "OTHER"
    candidate = {"pairs": [{"invoice_index": 0, "po_index": 0}], "recommendation": "APPROVE"}
    with patch("nodes.line_matcher.generate") as gemini:
        gemini.return_value = Generation(json.dumps(candidate), "test-model", 0)
        result = verdict(po, invoice)
    assert result["recommendation"] == "REJECT"
    assert "UNAUTHORIZED_ITEM" in flag_codes(result)
    assert result["line_coverage"]["verified"] == 0
    assert result["suggested_pairs"] == []


def test_advisory_pairs_cannot_allocate_quantity_or_approve():
    po, invoice = documents()
    invoice["items"][0].update(description="Possible Widget A variant", sku=None)
    suggestion = {"pairs": [{"invoice_index": 0, "po_index": 0}], "recommendation": "APPROVE"}
    with patch("nodes.line_matcher.generate") as gemini:
        gemini.return_value = Generation(json.dumps(suggestion), "test-model", 0)
        result = verdict(po, invoice)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert result["line_items"] == []
    assert result["suggested_pairs"][0]["po_index"] == 0


@pytest.mark.parametrize("payload", [
    "not JSON", '{"pairs":[{"invoice_index":-1,"po_index":0}]}',
    '{"pairs":[{"invoice_index":0,"po_index":99}]}',
    '{"pairs":[{"invoice_index":0,"po_index":0},{"invoice_index":0,"po_index":0}]}',
])
def test_invalid_or_ambiguous_advice_is_ignored(payload):
    po, invoice = documents()
    po["items"].append(deepcopy(po["items"][0]))
    with patch("nodes.line_matcher.generate") as gemini:
        gemini.return_value = Generation(payload, "test-model", 0)
        result = verdict(po, invoice)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert result["line_items"] == result["suggested_pairs"] == []


@pytest.mark.parametrize(("field", "value", "code", "recommendation"), [
    ("po_number", "PO-99", "PO_REFERENCE_MISMATCH", "REJECT"),
    ("po_number", None, "PO_REFERENCE_UNVERIFIED", "HOLD_FOR_REVIEW"),
    ("seller_gstin", "07AAKCC1645G1ZA", "GSTIN_MISMATCH", "REJECT"),
    ("gstin", None, "GSTIN_UNVERIFIED", "HOLD_FOR_REVIEW"),
    ("currency", "USD", "CURRENCY_UNVERIFIED", "HOLD_FOR_REVIEW"),
    ("total", 999, "MATH_MISMATCH", "REJECT"),
])
def test_header_findings_influence_recommendation(field, value, code, recommendation):
    po, invoice = documents()
    invoice[field] = value
    result = verdict(po, invoice)
    assert result["recommendation"] == recommendation
    assert code in flag_codes(result)


def test_zero_po_price_with_positive_billing_rejects_without_division():
    po, invoice = documents()
    po["items"][0]["unit_price"] = 0
    po["subtotal"] = po["total"] = 0
    result = verdict(po, invoice)
    assert result["recommendation"] == "REJECT"
    assert result["line_items"][0]["unit_price"]["variance_pct"] is None


def test_failed_state_is_left_alone():
    state = MatchingState()
    state.add_error("upstream failure")
    assert line_matcher_node(state).errors == ["upstream failure"]


def test_bad_amount_is_a_controlled_failure():
    po, invoice = documents()
    po["items"][0]["unit_price"] = "unreadable"
    state = line_matcher_node(MatchingState(po_data=po, invoice_data=invoice))
    assert state.status == "FAILED"
    assert state.matching_result == {}


def goods_receipt(*quantities):
    return {
        "receipt_number": "GRN-12", "po_number": "PO-42", "status": "POSTED",
        "items": [{"sku": "A42", "unit": "pcs", "quantity_received": quantity} for quantity in quantities],
    }


def three_way(po, invoice, receipt):
    with patch("nodes.line_matcher.generate") as model:
        state = line_matcher_node(MatchingState(po_data=po, invoice_data=invoice, receipt_data=receipt))
    model.assert_not_called()
    assert state.status == "COMPLETED"
    assert state.matching_result["matching_mode"] == "THREE_WAY"
    return state.matching_result


@pytest.mark.parametrize(("billed", "recommendation", "receipt_status"), [
    (2, "APPROVE", "WITHIN_RECEIPT"),
    (3, "APPROVE", "WITHIN_RECEIPT"),
    (4, "REJECT", "OVERBILL"),
])
def test_partial_receipt_limits_invoice_below_po_quantity(billed, recommendation, receipt_status):
    po, invoice = documents()
    update_line(invoice, quantity=billed)
    result = three_way(po, invoice, goods_receipt(3))
    quantity = result["line_items"][0]["quantity"]
    assert result["recommendation"] == recommendation
    assert quantity["receipt_is_partial"]
    assert quantity["accepted_quantity"] == 3
    assert quantity["receipt_status"] == receipt_status
    assert "QUANTITY_OVERBILL" not in flag_codes(result)


def test_split_receipt_and_invoice_lines_are_aggregated_before_checking_overbilling():
    po, invoice = documents()
    invoice["items"] = [dict(invoice["items"][0], quantity=2, subtotal=200) for _ in range(2)]
    invoice["subtotal"] = invoice["total"] = 400
    result = three_way(po, invoice, goods_receipt(1, 2))
    assert result["recommendation"] == "REJECT"
    for row in result["line_items"]:
        assert row["quantity"]["accepted_quantity"] == 3
        assert row["quantity"]["total_billed_against_po_line"] == 4
    assert "BILLED_EXCEEDS_RECEIPT" in flag_codes(result)


def test_excess_receiving_does_not_raise_the_po_quantity_limit():
    po, invoice = documents()
    update_line(invoice, quantity=6)
    result = three_way(po, invoice, goods_receipt(8))
    assert result["recommendation"] == "REJECT"
    assert {"RECEIPT_EXCEEDS_PO", "QUANTITY_OVERBILL"} <= flag_codes(result)
    assert "BILLED_EXCEEDS_RECEIPT" not in flag_codes(result)


@pytest.mark.parametrize("acceptance", [{"quantity_accepted": 3}, {"quantity_rejected": 2}])
def test_rejected_or_unaccepted_units_do_not_count(acceptance):
    po, invoice = documents()
    update_line(invoice, quantity=4)
    receipt = goods_receipt(5)
    receipt["items"][0].update(acceptance)
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == "REJECT"
    assert result["line_items"][0]["quantity"]["accepted_quantity"] == 3


def test_receipt_units_are_converted_before_comparing():
    po, invoice = documents()
    po["items"][0]["unit"] = "kg"
    update_line(invoice, quantity=3, unit="kg")
    receipt = goods_receipt(3000)
    receipt["items"][0]["unit"] = "g"
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == "APPROVE"
    assert result["line_items"][0]["quantity"]["accepted_quantity"] == 3


@pytest.mark.parametrize(("field", "value", "code", "recommendation"), [
    ("po_number", "PO-OTHER", "RECEIPT_PO_MISMATCH", "REJECT"),
    ("po_number", None, "RECEIPT_PO_UNVERIFIED", "HOLD_FOR_REVIEW"),
    ("receipt_number", None, "RECEIPT_NUMBER_MISSING", "HOLD_FOR_REVIEW"),
    ("status", "PENDING", "RECEIPT_NOT_POSTED", "HOLD_FOR_REVIEW"),
    ("status", "CANCELLED", "RECEIPT_NOT_POSTED", "HOLD_FOR_REVIEW"),
    ("vendor_gstin", "07AAKCC1645G1ZA", "RECEIPT_VENDOR_MISMATCH", "REJECT"),
])
def test_unverified_receipt_headers_never_approve(field, value, code, recommendation):
    po, invoice = documents()
    receipt = goods_receipt(5)
    receipt[field] = value
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == recommendation
    assert code in flag_codes(result)


@pytest.mark.parametrize("line_changes", [
    {"quantity_received": None},
    {"quantity_received": 2, "quantity_accepted": 2, "quantity_rejected": 1},
    {"unit": "box"},
    {"status": "PENDING"},
])
def test_uncertain_receipt_quantities_hold_without_inventing_a_shortage(line_changes):
    po, invoice = documents()
    receipt = goods_receipt(5)
    receipt["items"][0].update(line_changes)
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert result["line_items"][0]["quantity"]["accepted_quantity"] is None
    assert flag_codes(result) == {"RECEIPT_QUANTITY_UNVERIFIED"}


def test_billed_line_absent_from_verified_receipt_has_zero_received():
    po, invoice = documents()
    po["items"].append({"sku": "B", "unit": "pcs", "quantity_ordered": 1, "unit_price": 10})
    receipt = goods_receipt(1)
    receipt["items"][0]["sku"] = "B"
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == "REJECT"
    assert result["line_items"][0]["quantity"]["accepted_quantity"] == 0


def test_unbilled_po_lines_can_remain_open_after_valid_partial_receipt():
    po, invoice = documents()
    po["items"].append({"description": "Widget B", "sku": "B", "unit": "pcs", "quantity_ordered": 1, "unit_price": 10})
    result = three_way(po, invoice, goods_receipt(5))
    assert result["recommendation"] == "APPROVE"
    assert result["unmatched_po_items"] == ["Widget B"]


def test_unmatched_receipt_line_requires_review():
    po, invoice = documents()
    receipt = goods_receipt(5)
    receipt["items"][0]["sku"] = None
    result = three_way(po, invoice, receipt)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert result["receipt"]["unmatched_lines"] == [1]
    assert "RECEIPT_LINE_UNVERIFIED" in flag_codes(result)
