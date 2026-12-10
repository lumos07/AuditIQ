from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.purchase_order import PurchaseOrder
from tests.test_line_matcher import documents, flag_codes, goods_receipt, update_line
from utils.billing_ledger import record_billing
from utils.po_reconciliation import find_verified_pairs, reconcile


@pytest.fixture
def submit(tmp_path):
    ledger = tmp_path / "state" / "billing.sqlite3"

    def run(
        number, quantity, *, receipt_number="GRN-12", accepted=5,
        ordered=5, invoice_bytes=None, receipt_bytes=None, po_number="PO-42",
        po_override=None,
    ):
        po_data, invoice_data = documents()
        po_data["po_number"] = invoice_data["po_number"] = po_number
        po_data["items"][0]["quantity_ordered"] = ordered
        po_data["subtotal"] = po_data["total"] = ordered * 100
        if po_override is not None:
            po_data = deepcopy(po_override)
        invoice_data["invoice_number"] = number
        update_line(invoice_data, quantity=quantity)
        receipt_data = goods_receipt(accepted)
        receipt_data.update(receipt_number=receipt_number, po_number=po_number)

        invoice_pdf = tmp_path / f"invoice-{number}-{quantity}.pdf"
        invoice_pdf.write_bytes(invoice_bytes or f"{number} / {quantity}".encode())
        receipt_pdf = tmp_path / f"receipt-{receipt_number}-{accepted}.pdf"
        receipt_pdf.write_bytes(receipt_bytes or f"{receipt_number} / {accepted}".encode())
        po = PurchaseOrder.model_validate(po_data)
        invoice = Invoice.model_validate(invoice_data)
        receipt = GoodsReceipt.model_validate(receipt_data)
        result = reconcile(po, invoice, find_verified_pairs(po, invoice), receipt=receipt)
        record_billing(ledger, invoice_pdf, receipt_pdf, po, invoice, receipt, result)
        return result

    return run


def test_split_billing_consumes_remaining_receipt_across_distinct_invoices(submit):
    first = submit("INV-1", 2)
    too_much = submit("INV-2", 4)
    second = submit("INV-2", 3)
    third = submit("INV-3", 1)
    assert first["billing_recorded"] and second["billing_recorded"]
    assert too_much["recommendation"] == third["recommendation"] == "REJECT"
    assert "CUMULATIVE_RECEIPT_OVERBILL" in flag_codes(too_much)
    assert "CUMULATIVE_PO_OVERBILL" in flag_codes(third)
    assert second["line_items"][0]["quantity"]["previously_billed_against_receipt"] == 2
    assert third["line_items"][0]["quantity"]["remaining_receipt_before_invoice"] == 0


def test_reencoded_duplicate_invoice_cannot_consume_more_capacity(submit):
    assert submit("INV-1", 2, invoice_bytes=b"first PDF")["billing_recorded"]
    duplicate = submit("  inv-1  ", 2, invoice_bytes=b"reissued PDF")
    assert duplicate["recommendation"] == "REJECT"
    assert flag_codes(duplicate) == {"DUPLICATE_INVOICE"}
    assert not duplicate["billing_recorded"]
    assert submit("INV-2", 3)["billing_recorded"]


def test_identical_invoice_pdf_rejected_when_extracted_number_changes(submit):
    assert submit("INV-1", 2, invoice_bytes=b"same invoice PDF")["billing_recorded"]
    duplicate = submit("INV-2", 2, invoice_bytes=b"same invoice PDF")
    assert flag_codes(duplicate) == {"DUPLICATE_INVOICE"}


def test_receipt_scope_and_po_scope_are_checked_independently(submit):
    assert submit("INV-1", 3, receipt_number="GRN-1", accepted=3)["billing_recorded"]
    result = submit("INV-2", 3, receipt_number="GRN-2", accepted=3)
    assert result["recommendation"] == "REJECT"
    assert flag_codes(result) == {"CUMULATIVE_PO_OVERBILL"}
    accepted = submit("INV-3", 2, receipt_number="GRN-2", accepted=3)
    quantity = accepted["line_items"][0]["quantity"]
    assert accepted["billing_recorded"]
    assert quantity["previously_billed_against_po"] == 3
    assert quantity["previously_billed_against_receipt"] == 0


def test_reuploaded_receipt_cannot_increase_its_accepted_quantity(submit):
    assert submit("INV-1", 2, accepted=3)["billing_recorded"]
    result = submit("INV-2", 2, accepted=5)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert flag_codes(result) == {"RECEIPT_CHANGED"}
    assert submit("INV-3", 1, accepted=3)["billing_recorded"]


def test_same_receipt_pdf_cannot_reset_quantity_using_a_new_receipt_number(submit):
    assert submit("INV-1", 2, accepted=3, receipt_bytes=b"same receipt")["billing_recorded"]
    result = submit("INV-2", 2, accepted=3, receipt_number="GRN-X", receipt_bytes=b"same receipt")
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert flag_codes(result) == {"RECEIPT_IDENTITY_CHANGED"}


def test_reuploaded_po_cannot_increase_its_ordered_quantity(submit):
    assert submit("INV-1", 2, ordered=3, accepted=3)["billing_recorded"]
    result = submit("INV-2", 2, ordered=5, accepted=3)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert flag_codes(result) == {"PO_CHANGED"}


def test_missing_invoice_number_holds_without_reserving_capacity(submit):
    result = submit(None, 3)
    assert result["recommendation"] == "HOLD_FOR_REVIEW"
    assert flag_codes(result) == {"INVOICE_NUMBER_MISSING"}
    assert submit("INV-1", 5)["billing_recorded"]


def test_fractional_splits_use_exact_decimal_balances(submit):
    assert submit("INV-1", "0.1", accepted="0.3")["billing_recorded"]
    assert submit("INV-2", "0.2", accepted="0.3")["billing_recorded"]
    result = submit("INV-3", "0.0001", accepted="0.3")
    assert result["recommendation"] == "REJECT"
    assert "CUMULATIVE_RECEIPT_OVERBILL" in flag_codes(result)


def test_concurrent_invoices_cannot_reserve_the_same_capacity_twice(tmp_path):
    po_data, invoice_data = documents()
    po = PurchaseOrder.model_validate(po_data)
    receipt = GoodsReceipt.model_validate(goods_receipt(5))
    receipt_pdf = tmp_path / "receipt.pdf"
    receipt_pdf.write_bytes(b"receipt")
    ledger = tmp_path / "billing.sqlite3"
    ready = Barrier(2)

    def run(number):
        data = deepcopy(invoice_data)
        data["invoice_number"] = number
        update_line(data, quantity=3)
        invoice = Invoice.model_validate(data)
        pdf = tmp_path / f"{number}.pdf"
        pdf.write_bytes(number.encode())
        result = reconcile(po, invoice, find_verified_pairs(po, invoice), receipt=receipt)
        ready.wait(timeout=5)
        record_billing(ledger, pdf, receipt_pdf, po, invoice, receipt, result)
        return result

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, ["INV-1", "INV-2"]))
    assert sorted(result["recommendation"] for result in results) == ["APPROVE", "REJECT"]
    assert sum(result["billing_recorded"] for result in results) == 1
