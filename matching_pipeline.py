"""
Purchase order, invoice, and goods receipt reconciliation.

Reconciles an invoice against a purchase order and available receipt evidence.
Produces verified line allocations, variance analysis, advisory suggestions,
and an APPROVE / HOLD_FOR_REVIEW / REJECT recommendation.

Pipeline flow:
  match_extractor → match_structurer → line_matcher → END
"""
import asyncio
import logging
import traceback
import uuid
from pathlib import Path
from typing import Any

from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.matching_state import MatchingState
from models.purchase_order import PurchaseOrder
from models.settings import settings
from nodes.match_extractor import match_extractor_node
from nodes.match_structurer import match_structurer_node
from nodes.line_matcher import line_matcher_node
from utils.billing_ledger import record_billing

logger = logging.getLogger("MatchingPipeline")


class MatchingPipeline:
    def __init__(self):
        self.app = None
        self._build()

    def _build(self):
        workflow = StateGraph(MatchingState)

        workflow.add_node("match_extractor",  match_extractor_node)
        workflow.add_node("match_structurer", match_structurer_node)
        workflow.add_node("line_matcher",     line_matcher_node)

        workflow.set_entry_point("match_extractor")
        workflow.add_edge("match_extractor",  "match_structurer")
        workflow.add_edge("match_structurer", "line_matcher")
        workflow.add_edge("line_matcher",     END)

        memory = MemorySaver()
        self.app = workflow.compile(checkpointer=memory)
        logger.info("MatchingPipeline initialised")

    async def process(
        self,
        po_file_path: str,
        po_filename: str,
        invoice_file_path: str,
        invoice_filename: str,
        receipt_file_path: str = "",
        receipt_filename: str = "",
    ) -> dict[str, Any]:
        """
        Run the full matching pipeline.

        Returns a dict with keys:
          status, matching_result, po_data, invoice_data, receipt_data, messages
        Raises Exception on pipeline failure (propagates error list as message).
        """
        initial_state = MatchingState(
            po_file_path=po_file_path,
            po_filename=po_filename,
            invoice_file_path=invoice_file_path,
            invoice_filename=invoice_filename,
            receipt_file_path=receipt_file_path,
            receipt_filename=receipt_filename,
        )

        thread_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}

        try:
            async for _ in self.app.astream(initial_state, config=config):
                pass
        except Exception as exc:
            logger.error(f"Pipeline stream error: {exc}")
            logger.error(traceback.format_exc())
            raise

        final = self.app.get_state(config).values

        # Support both dict and object final states (LangGraph version differences)
        def _get(key, default=None):
            if isinstance(final, dict):
                return final.get(key, default)
            return getattr(final, key, default)

        errors   = _get("errors", [])
        status   = _get("status", "FAILED")
        messages = _get("messages", [])
        result   = _get("matching_result", {})
        po_data  = _get("po_data", {})
        inv_data = _get("invoice_data", {})

        receipt_data = _get("receipt_data")

        if errors:
            raise Exception(" | ".join(errors))

        po = PurchaseOrder.model_validate(po_data)
        invoice = Invoice.model_validate(inv_data)
        receipt = GoodsReceipt.model_validate(receipt_data) if receipt_data is not None else None
        if receipt is not None:
            await asyncio.to_thread(
                record_billing, settings.billing_ledger_path, Path(invoice_file_path),
                Path(receipt_file_path), po, invoice, receipt, result,
            )
            messages = [*messages, f"Billing ledger decision: {result['recommendation']}"]
        return {
            "status":          status,
            "matching_result": result,
            "po_data":         po.model_dump(mode="json", exclude_unset=True),
            "invoice_data":    invoice.model_dump(mode="json", exclude_unset=True),
            "receipt_data":    receipt.model_dump(mode="json", exclude_unset=True) if receipt is not None else None,
            "messages":        messages,
        }
