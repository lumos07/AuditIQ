"""Deterministic invoice checks using values supported by the document."""

import re
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import BaseModel

from models.invoice import Invoice
from utils.hsn_validator import lookup_hsn

ZERO = Decimal("0")
INVOICE_TOLERANCE = Decimal("1")
LINE_TOLERANCE = Decimal("0.01")
TAX_RATE_TOLERANCE = Decimal("0.5")
GSTIN_PATTERN = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]Z[A-Z0-9]")


class Finding(BaseModel):
    type: str
    severity: Literal["ERROR", "WARNING"]
    message: str
    field: str | None = None
    item_index: int | None = None


class InvoiceValidation(BaseModel):
    status: Literal["PASSED", "NEEDS_REVIEW", "FAILED"]
    error_count: int
    warning_count: int
    anomalies: list[Finding]

    def snapshot(self) -> dict:
        return {
            "validation": self.model_dump(exclude={"anomalies"}),
            "anomalies": [finding.model_dump(exclude_none=True) for finding in self.anomalies],
        }


def validate_invoice(invoice: Invoice) -> InvoiceValidation:
    findings: list[Finding] = []
    with localcontext() as context:
        context.prec = 40
        _check_totals(invoice, findings)
        _check_gstins(invoice, findings)
        _check_items(invoice, findings)
    error_count = sum(finding.severity == "ERROR" for finding in findings)
    return InvoiceValidation(
        status="FAILED" if error_count else "NEEDS_REVIEW" if findings else "PASSED",
        error_count=error_count,
        warning_count=len(findings) - error_count,
        anomalies=findings,
    )


def _check_totals(invoice: Invoice, findings: list[Finding]) -> None:
    for field in ("subtotal", "total"):
        if getattr(invoice, field) is None:
            findings.append(Finding(
                type="MISSING_AMOUNT", severity="WARNING", field=field,
                message=f"Invoice {field} is missing.",
            ))
    if invoice.subtotal is None or invoice.total is None:
        return

    tax = sum((value or ZERO for value in (invoice.cgst, invoice.sgst, invoice.igst, invoice.cess)), ZERO)
    expected = invoice.subtotal + tax + (invoice.rounding or ZERO)
    difference = abs(invoice.total - expected)
    if difference > INVOICE_TOLERANCE or (invoice.total == ZERO and expected != ZERO):
        findings.append(Finding(
            type="MATH_MISMATCH", severity="ERROR", field="total",
            message=f"Invoice total {invoice.total:.2f} differs from subtotal plus taxes and rounding "
                    f"({expected:.2f}) by {difference:.2f}.",
        ))


def _check_gstins(invoice: Invoice, findings: list[Finding]) -> None:
    for field in ("gstin", "seller_gstin"):
        value = getattr(invoice, field)
        if value and not GSTIN_PATTERN.fullmatch(value.strip().upper()):
            findings.append(Finding(
                type="INVALID_GSTIN", severity="WARNING", field=field,
                message=f"The {field} field does not match the 15-character GSTIN format.",
            ))


def _check_items(invoice: Invoice, findings: list[Finding]) -> None:
    if not invoice.items:
        findings.append(Finding(
            type="MISSING_ITEMS", severity="WARNING", field="items",
            message="There are no line items to reconcile.",
        ))
        return

    for index, item in enumerate(invoice.items):
        if item.quantity is None or item.unit_price is None or item.subtotal is None:
            findings.append(Finding(
                type="MISSING_LINE_AMOUNT", severity="WARNING", item_index=index,
                message=f"Item {index + 1} needs a quantity, unit price, and stated subtotal.",
            ))
        else:
            expected = item.quantity * item.unit_price - (item.discount or ZERO)
            if abs(item.subtotal - expected) > LINE_TOLERANCE:
                findings.append(Finding(
                    type="LINE_SUBTOTAL_MISMATCH", severity="ERROR", item_index=index,
                    message=f"Item {index + 1} subtotal {item.subtotal:.2f} differs from "
                            f"quantity × unit price less discount ({expected:.2f}).",
                ))
        rate = item.tax_rate
        if item.gst_amount is not None and item.subtotal is not None:
            if rate is None and item.subtotal != ZERO:
                rate = item.gst_amount / item.subtotal * 100
            if item.tax_rate is not None:
                expected_tax = item.subtotal * item.tax_rate / 100
                if abs(item.gst_amount - expected_tax) > LINE_TOLERANCE:
                    findings.append(Finding(
                        type="LINE_GST_AMOUNT_MISMATCH", severity="ERROR", item_index=index,
                        message=f"Item {index + 1} GST amount {item.gst_amount:.2f} differs from "
                                f"taxable subtotal × stated rate ({expected_tax:.2f}).",
                    ))
        _check_item_rate(index, item.hsn, rate, findings)

    stated_subtotals = [item.subtotal for item in invoice.items if item.subtotal is not None]
    if invoice.subtotal is not None and len(stated_subtotals) == len(invoice.items):
        expected = sum(stated_subtotals, ZERO) - (invoice.discount or ZERO) + (invoice.charges or ZERO)
        if abs(invoice.subtotal - expected) > INVOICE_TOLERANCE:
            findings.append(Finding(
                type="SUBTOTAL_MISMATCH", severity="ERROR", field="subtotal",
                message=f"Invoice subtotal {invoice.subtotal:.2f} differs from line subtotals "
                        f"after invoice discounts and charges ({expected:.2f}).",
            ))


def _check_item_rate(
    index: int, hsn: str | None, rate: Decimal | None, findings: list[Finding],
) -> None:
    label = f"Item {index + 1}"
    normalized = re.sub(r"\s+", "", hsn or "")
    entry = lookup_hsn(normalized) if re.fullmatch(r"(?:[0-9]{2}){1,4}", normalized) else None
    if entry is None:
        findings.append(Finding(
            type="HSN_UNVERIFIED", severity="WARNING", item_index=index,
            message=f"{label} has no HSN match in the bundled reference table.",
        ))
    if rate is None:
        findings.append(Finding(
            type="LINE_GST_RATE_UNVERIFIED", severity="WARNING", item_index=index,
            message=f"{label} has no stated GST rate or line tax amount from which to derive it.",
        ))
    if entry is None or rate is None:
        return

    expected = Decimal(str(entry["rate"]))
    if len(normalized) == 2 or entry["matched_code"] != normalized or entry.get("conditional"):
        findings.append(Finding(
            type="HSN_RATE_UNVERIFIED", severity="WARNING", item_index=index,
            message=f"{label} requires a review of its HSN classification or conditional rate.",
        ))
    elif abs(rate - expected) > TAX_RATE_TOLERANCE:
        findings.append(Finding(
            type="HSN_RATE_MISMATCH", severity="ERROR", item_index=index,
            message=f"{label} GST rate {rate:.2f}% differs from the bundled reference rate {expected:.2f}%.",
        ))
