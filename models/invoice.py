"""Shared invoice data contract for extraction and human review."""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, PlainSerializer


def reject_boolean(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Expected a decimal number")
    return value


InvoiceNumber = Annotated[
    Decimal,
    BeforeValidator(reject_boolean),
    Field(max_digits=16, decimal_places=6, allow_inf_nan=False),
    PlainSerializer(float, return_type=float, when_used="json"),
]


class InvoiceItem(BaseModel):
    description: str | None = None
    sku: str | None = None
    unit: str | None = None
    hsn: str | None = None
    quantity: InvoiceNumber | None = None
    unit_price: InvoiceNumber | None = None
    discount: InvoiceNumber | None = None
    subtotal: InvoiceNumber | None = None
    tax_rate: InvoiceNumber | None = None
    gst_amount: InvoiceNumber | None = None


class Withholding(BaseModel):
    porcentaje: InvoiceNumber | None = None
    monto: InvoiceNumber | None = None


class Invoice(BaseModel):
    invoice_number: str | None = None
    po_number: str | None = None
    gstin: str | None = None
    seller_gstin: str | None = None
    seller_fssai: str | None = None
    customer_name: str | None = None
    customer_address: str | None = None
    codigo_cliente: str | None = None
    place_of_supply: str | None = None
    payment_method: str | None = None
    currency: str | None = None
    items: list[InvoiceItem] = Field(default_factory=list)
    subtotal: InvoiceNumber | None = None
    discount: InvoiceNumber | None = None
    charges: InvoiceNumber | None = None
    cgst: InvoiceNumber | None = None
    sgst: InvoiceNumber | None = None
    igst: InvoiceNumber | None = None
    cess: InvoiceNumber | None = None
    rounding: InvoiceNumber | None = None
    total: InvoiceNumber | None = None
    detraccion: Withholding | None = None


class InvoiceSubmission(Invoice):
    filename: str | None = Field(default=None, alias="_filename")


class InvoiceCorrection(BaseModel):
    job_id: str
    corrected_data: Invoice
