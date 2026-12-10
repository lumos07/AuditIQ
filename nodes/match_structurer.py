"""Structure the documents used by the matching pipeline."""
import logging

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.matching_state import MatchingState
from models.purchase_order import PurchaseOrder
from models.po_prompts import generate_po_extraction_prompts, generate_receipt_extraction_prompts
from models.prompts import generate_extraction_prompts
from utils.gemini import generate

logger = logging.getLogger("MatchStructurer")


def match_structurer_node(state: MatchingState) -> MatchingState:
    if state.failed:
        return state

    state = state.set_stage("document_structuring")

    documents = [
        ("PO", state.po_text, generate_po_extraction_prompts, PurchaseOrder, "po_data"),
        ("Invoice", state.invoice_text, generate_extraction_prompts, Invoice, "invoice_data"),
    ]
    if state.receipt_file_path:
        documents.append((
            "Goods receipt", state.receipt_text, generate_receipt_extraction_prompts, GoodsReceipt, "receipt_data",
        ))

    for label, text, build_prompt, schema, field in documents:
        try:
            system, prompt = build_prompt(text)
            data = generate(prompt, system_instruction=system, json_output=True, temperature=0.1).json_object()
            document = schema.model_validate(data)
        except Exception as exc:
            logger.warning("Unable to structure %s", label, exc_info=True)
            return state.add_error(f"Error structuring {label}: {exc}")
        setattr(state, field, data)
        state.add_message(f"{label} structured: {len(document.items)} line item(s)")
    return state
