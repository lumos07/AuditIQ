"""Verify line allocations in Python and optionally suggest unresolved pairs."""

import logging

from pydantic import ValidationError

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.matching_state import MatchingState
from models.po_prompts import generate_matching_prompts
from models.purchase_order import LineSuggestions, PurchaseOrder
from utils.gemini import generate
from utils.po_reconciliation import find_verified_pairs, reconcile

logger = logging.getLogger("LineMatcher")


def _suggest_pairs(po: PurchaseOrder, invoice: Invoice, verified_pairs: dict[int, int]) -> LineSuggestions:
    fields = {"description", "sku", "hsn", "unit"}
    system, user = generate_matching_prompts(
        {"items": [
            {"po_index": index, **item.model_dump(include=fields, exclude_none=True)}
            for index, item in enumerate(po.items)
        ]},
        {"items": [
            {"invoice_index": index, **item.model_dump(include=fields, exclude_none=True)}
            for index, item in enumerate(invoice.items) if index not in verified_pairs
        ]},
    )
    response = generate(user, system_instruction=system, json_output=True, temperature=0)
    return LineSuggestions.model_validate(response.json_object())


def line_matcher_node(state: MatchingState) -> MatchingState:
    if state.failed:
        return state

    state.set_stage("line_matching")
    if not state.po_data:
        return state.add_error("PO data is empty — cannot run matching")
    if not state.invoice_data:
        return state.add_error("Invoice data is empty — cannot run matching")

    try:
        po = PurchaseOrder.model_validate(state.po_data)
        invoice = Invoice.model_validate(state.invoice_data)
        receipt = GoodsReceipt.model_validate(state.receipt_data) if state.receipt_data is not None else None
    except ValidationError:
        return state.add_error("Invalid purchase order, invoice, or goods receipt fields in reconciliation")

    verified_pairs = find_verified_pairs(po, invoice)
    suggestions = None
    if po.items and len(verified_pairs) < len(invoice.items):
        try:
            suggestions = _suggest_pairs(po, invoice, verified_pairs)
        except Exception:
            logger.warning("Advisory line suggestions unavailable", exc_info=True)
            state.add_message("Advisory suggestions unavailable. Unverified lines require manual review.")

    if state.receipt_file_path and receipt is None:
        return state.add_error("Goods receipt data is missing")

    state.matching_result = reconcile(po, invoice, verified_pairs, suggestions, receipt=receipt)
    state.status = "COMPLETED"
    result = state.matching_result
    return state.add_message(f"Matching complete: {result['match_status']} → {result['recommendation']}")
