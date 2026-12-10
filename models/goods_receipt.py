"""Structured goods receipt with quantities as recorded by receiving."""

from typing import Literal

from pydantic import BaseModel, Field

from models.invoice import InvoiceNumber


class GoodsReceiptItem(BaseModel):
    description: str | None = None
    sku: str | None = None
    unit: str | None = None
    status: Literal["ACCEPTED", "REJECTED", "PENDING"] | None = None
    quantity_received: InvoiceNumber | None = None
    quantity_accepted: InvoiceNumber | None = None
    quantity_rejected: InvoiceNumber | None = None


class GoodsReceipt(BaseModel):
    receipt_number: str | None = None
    po_number: str | None = None
    receipt_date: str | None = None
    vendor_gstin: str | None = None
    status: Literal["POSTED", "PENDING", "CANCELLED"] | None = None
    items: list[GoodsReceiptItem] = Field(default_factory=list)
