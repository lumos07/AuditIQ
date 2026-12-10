"""Structured purchase order data and advisory line suggestions."""

from pydantic import BaseModel, Field, StrictInt

from models.invoice import InvoiceNumber


class PurchaseOrderItem(BaseModel):
    description: str | None = None
    sku: str | None = None
    hsn: str | None = None
    unit: str | None = None
    quantity_ordered: InvoiceNumber | None = None
    unit_price: InvoiceNumber | None = None
    subtotal: InvoiceNumber | None = None
    tax_rate: InvoiceNumber | None = None


class PurchaseOrder(BaseModel):
    po_number: str | None = None
    po_date: str | None = None
    delivery_date: str | None = None
    payment_terms: str | None = None
    currency: str | None = None
    vendor_gstin: str | None = None
    vendor_name: str | None = None
    buyer_gstin: str | None = None
    buyer_name: str | None = None
    items: list[PurchaseOrderItem] = Field(default_factory=list)
    subtotal: InvoiceNumber | None = None
    tax_amount: InvoiceNumber | None = None
    total: InvoiceNumber | None = None
    notes: str | None = None


class LineSuggestion(BaseModel):
    invoice_index: StrictInt
    po_index: StrictInt


class LineSuggestions(BaseModel):
    pairs: list[LineSuggestion]
