"""Verify purchase order allocations using extracted document evidence."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

from models.goods_receipt import GoodsReceipt, GoodsReceiptItem
from models.invoice import Invoice, InvoiceItem
from models.purchase_order import LineSuggestions, PurchaseOrder, PurchaseOrderItem
from utils.invoice_validation import GSTIN_PATTERN, validate_invoice

PRICE_MATCH = Decimal("2")
PRICE_REVIEW = Decimal("5")
ZERO = Decimal("0")

# Factor converts a unit into its dimension's base unit.
UNITS = {
    name: (base, Decimal(factor))
    for base, factor, aliases in [
        ("pcs", "1", "pc pcs piece pieces ea each unit units nos"),
        ("g", "1", "g gram grams"),
        ("g", "1000", "kg kilogram kilograms"),
        ("ml", "1", "ml milliliter milliliters millilitre millilitres"),
        ("ml", "1000", "l litre litres liter liters"),
        ("mm", "1", "mm millimeter millimeters millimetre millimetres"),
        ("mm", "10", "cm centimeter centimeters centimetre centimetres"),
        ("mm", "1000", "m meter meters metre metres"),
    ]
    for name in aliases.split()
}


def _key(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _number(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _variance(actual: Decimal | None, expected: Decimal | None) -> Decimal | None:
    return actual - expected if actual is not None and expected is not None else None


def _percent(difference: Decimal | None, base: Decimal | None) -> Decimal | None:
    return difference * 100 / abs(base) if difference is not None and base else None


def find_verified_pairs(po: PurchaseOrder, invoice: Invoice) -> dict[int, int]:
    return _pair_po_lines(po, invoice.items)


def _pair_po_lines(po: PurchaseOrder, items: Sequence[InvoiceItem | GoodsReceiptItem]) -> dict[int, int]:
    sku_index = defaultdict(list)
    description_index = defaultdict(list)
    for index, item in enumerate(po.items):
        if _key(item.sku):
            sku_index[_key(item.sku)].append(index)
        if _key(item.description):
            description_index[_key(item.description)].append(index)

    pairs = {}
    for index, item in enumerate(items):
        sku = _key(item.sku)
        candidates = sku_index.get(sku, [])
        if not candidates and _key(item.description):
            candidates = [
                candidate for candidate in description_index[_key(item.description)]
                if not sku or _key(po.items[candidate].sku) in ("", sku)
            ]
        if len(candidates) == 1:
            pairs[index] = candidates[0]
    return pairs


def _unit_ratio(invoice_unit: str | None, po_unit: str | None) -> Decimal | None:
    invoice_key, po_key = _key(invoice_unit), _key(po_unit)
    if not invoice_key or not po_key:
        return None
    if invoice_key == po_key:
        return Decimal("1")
    invoice_base, invoice_factor = UNITS.get(invoice_key, (None, None))
    po_base, po_factor = UNITS.get(po_key, (None, None))
    if invoice_base and invoice_base == po_base:
        return invoice_factor / po_factor
    return None


def _flag(flags: list, severity: str, code: str, message: str) -> None:
    flags.append({"severity": severity, "code": code, "message": message})


def _header(po: PurchaseOrder, invoice: Invoice, flags: list) -> tuple[dict, bool, bool]:
    header = {}
    for name, po_value, invoice_value in (
        ("vendor_gstin", po.vendor_gstin, invoice.seller_gstin),
        ("buyer_gstin", po.buyer_gstin, invoice.gstin),
    ):
        expected, actual = _key(po_value).upper(), _key(invoice_value).upper()
        if not GSTIN_PATTERN.fullmatch(expected) or not GSTIN_PATTERN.fullmatch(actual):
            status = "UNVERIFIED"
            _flag(flags, "WARNING", "GSTIN_UNVERIFIED", f"{name.replace('_', ' ').title()} is missing or invalid.")
        elif expected != actual:
            status = "MISMATCH"
            _flag(flags, "ERROR", "GSTIN_MISMATCH", f"{name.replace('_', ' ').title()} differs.")
        else:
            status = "MATCH"
        header[name] = {"po": po_value, "invoice": invoice_value, "status": status}

    ref_matches = bool(_key(po.po_number) and _key(po.po_number) == _key(invoice.po_number))
    if not ref_matches:
        if _key(po.po_number) and _key(invoice.po_number):
            _flag(flags, "ERROR", "PO_REFERENCE_MISMATCH", "The invoice refers to a different purchase order.")
        else:
            _flag(flags, "WARNING", "PO_REFERENCE_UNVERIFIED", "A purchase order reference is missing.")

    po_currency, invoice_currency = _key(po.currency), _key(invoice.currency)
    currency_matches = bool(re.fullmatch(r"[a-z]{3}", po_currency) and po_currency == invoice_currency)
    if not currency_matches:
        _flag(flags, "WARNING", "CURRENCY_UNVERIFIED", "Currencies differ or are missing. Monetary values were not compared.")
    return header, ref_matches, currency_matches


def _advisory_pairs(
    suggestions: LineSuggestions | None, unmatched: list[int], po: PurchaseOrder, invoice: Invoice,
) -> list[dict]:
    if suggestions is None:
        return []
    valid_invoice_indices = set(unmatched)
    counts = Counter(pair.invoice_index for pair in suggestions.pairs)
    candidates = []
    for pair in suggestions.pairs:
        if not (
            pair.invoice_index in valid_invoice_indices and counts[pair.invoice_index] == 1
            and 0 <= pair.po_index < len(po.items)
        ):
            continue
        po_sku = _key(po.items[pair.po_index].sku)
        invoice_sku = _key(invoice.items[pair.invoice_index].sku)
        if not po_sku or not invoice_sku or po_sku == invoice_sku:
            candidates.append(pair.model_dump())
    return candidates


def _check_price(actual: Decimal | None, expected: Decimal | None, flags: list, label: str) -> dict:
    difference = _variance(actual, expected)
    percent = _percent(difference, expected)
    if difference is None:
        status = "UNVERIFIED"
        _flag(flags, "WARNING", "PRICE_UNVERIFIED", f"{label} has no comparable unit price.")
    elif (expected == ZERO and actual != ZERO) or (percent is not None and abs(percent) > PRICE_REVIEW):
        status = "MISMATCH"
        _flag(flags, "ERROR", "PRICE_VARIANCE", f"{label} exceeds the 5% unit-price tolerance.")
    elif percent is not None and abs(percent) > PRICE_MATCH:
        status = "WARNING"
        _flag(flags, "WARNING", "PRICE_VARIANCE", f"{label} has a unit-price variance above 2%.")
    else:
        status = "MATCH"
    return {
        "po_price": _number(expected), "invoice_price": _number(actual), "variance": _number(difference),
        "variance_pct": _number(percent), "status": status,
    }


@dataclass
class ReceiptEvidence:
    accepted: dict[int, Decimal]
    unknown_po_lines: set[int]
    complete: bool
    matching_lines: int
    unmatched_lines: list[int]
    reference_status: str


def _accepted_quantity(item: GoodsReceiptItem) -> Decimal | None:
    received, accepted, rejected = item.quantity_received, item.quantity_accepted, item.quantity_rejected
    if item.status == "PENDING" or any(
        quantity is not None and quantity < ZERO for quantity in (received, accepted, rejected)
    ):
        return None
    if received is not None and (accepted or ZERO) + (rejected or ZERO) > received:
        return None
    if item.status == "REJECTED":
        return ZERO if accepted in (None, ZERO) else None
    if received is not None and accepted is None:
        return received - (rejected or ZERO)
    return accepted


def _verify_receipt(po: PurchaseOrder, receipt: GoodsReceipt, flags: list) -> ReceiptEvidence:
    po_ref, receipt_ref = _key(po.po_number), _key(receipt.po_number)
    reference_status = "MATCH"
    if not po_ref or not receipt_ref:
        reference_status = "UNVERIFIED"
        _flag(flags, "WARNING", "RECEIPT_PO_UNVERIFIED", "The goods receipt does not establish a PO reference.")
    elif po_ref != receipt_ref:
        reference_status = "MISMATCH"
        _flag(flags, "ERROR", "RECEIPT_PO_MISMATCH", "The goods receipt refers to a different purchase order.")

    eligible = reference_status == "MATCH"
    if not _key(receipt.receipt_number):
        eligible = False
        _flag(flags, "WARNING", "RECEIPT_NUMBER_MISSING", "The goods receipt number is missing.")
    if receipt.status in ("PENDING", "CANCELLED"):
        eligible = False
        _flag(flags, "WARNING", "RECEIPT_NOT_POSTED", f"The goods receipt is {receipt.status.lower()}.")
    if receipt.vendor_gstin:
        supplier = _key(receipt.vendor_gstin).upper()
        po_supplier = _key(po.vendor_gstin).upper()
        if not GSTIN_PATTERN.fullmatch(supplier) or not GSTIN_PATTERN.fullmatch(po_supplier):
            eligible = False
            _flag(flags, "WARNING", "RECEIPT_VENDOR_UNVERIFIED", "The goods receipt vendor GSTIN could not be verified.")
        elif supplier != po_supplier:
            eligible = False
            _flag(flags, "ERROR", "RECEIPT_VENDOR_MISMATCH", "The goods receipt vendor differs from the PO vendor.")

    pairs = _pair_po_lines(po, receipt.items)
    unmatched = [index for index in range(len(receipt.items)) if index not in pairs]
    if not receipt.items:
        _flag(flags, "WARNING", "RECEIPT_LINES_MISSING", "The goods receipt contains no verified item quantities.")
    for index in unmatched:
        _flag(flags, "WARNING", "RECEIPT_LINE_UNVERIFIED", f"Receipt line {index + 1} has no unique PO match.")

    accepted = defaultdict(Decimal)
    unknown = set()
    for receipt_index, po_index in pairs.items():
        line = receipt.items[receipt_index]
        quantity = _accepted_quantity(line)
        ratio = _unit_ratio(line.unit, po.items[po_index].unit)
        if quantity is None or ratio is None:
            unknown.add(po_index)
            _flag(
                flags, "WARNING", "RECEIPT_QUANTITY_UNVERIFIED",
                f"Receipt line {receipt_index + 1} has missing or inconsistent quantities or incompatible units.",
            )
        else:
            accepted[po_index] += quantity * ratio
    if eligible:
        for index, quantity in accepted.items():
            ordered = po.items[index].quantity_ordered
            if ordered is not None and quantity > ordered:
                _flag(
                    flags, "WARNING", "RECEIPT_EXCEEDS_PO",
                    f"Accepted quantity for PO line {index + 1} exceeds its ordered quantity.",
                )

    return ReceiptEvidence(
        accepted=dict(accepted), unknown_po_lines=unknown,
        complete=eligible and bool(receipt.items) and not unmatched,
        matching_lines=len(pairs), unmatched_lines=unmatched, reference_status=reference_status,
    )


@dataclass(frozen=True)
class BillingQuantity:
    po_index: int
    line_key: str
    unit_key: tuple[str, Decimal]
    ordered: Decimal
    accepted: Decimal
    billed: Decimal


def billing_quantities(po: PurchaseOrder, invoice: Invoice, receipt: GoodsReceipt) -> list[BillingQuantity] | None:
    """Build exact quantities for an otherwise approvable three-way match."""
    evidence = _verify_receipt(po, receipt, [])
    if not evidence.complete or evidence.unknown_po_lines:
        return None

    pairs = find_verified_pairs(po, invoice)
    if len(pairs) != len(invoice.items):
        return None

    totals = defaultdict(Decimal)
    for invoice_index, po_index in pairs.items():
        item = invoice.items[invoice_index]
        ratio = _unit_ratio(item.unit, po.items[po_index].unit)
        if ratio is None or item.quantity is None or item.quantity < ZERO:
            return None
        totals[po_index] += item.quantity * ratio

    lines = []
    seen = set()
    for index, item in enumerate(po.items):
        if _key(item.sku):
            key = f"sku:{_key(item.sku)}"
        elif _key(item.description):
            key = f"description:{_key(item.description)}"
        else:
            return None
        if key in seen or not _key(item.unit) or item.quantity_ordered is None or item.quantity_ordered < ZERO:
            return None
        seen.add(key)
        unit = _key(item.unit)
        lines.append(BillingQuantity(
            index, key, UNITS.get(unit, (unit, Decimal("1"))), item.quantity_ordered,
            evidence.accepted.get(index, ZERO), totals[index],
        ))
    return lines


def _compare_receipt(
    evidence: ReceiptEvidence, po_index: int, ordered: Decimal | None,
    billed: Decimal | None, known_billed: Decimal, flags: list,
) -> dict:
    label = f"PO line {po_index + 1}"
    accepted = evidence.accepted.get(po_index, ZERO) if evidence.complete and po_index not in evidence.unknown_po_lines else None
    if accepted is None:
        status = "UNVERIFIED"
    elif known_billed > accepted:
        status = "OVERBILL"
        _flag(flags, "ERROR", "BILLED_EXCEEDS_RECEIPT", f"{label} bills {known_billed} against {accepted} accepted units.")
    elif billed is None:
        status = "UNVERIFIED"
    else:
        status = "WITHIN_RECEIPT"

    return {
        "accepted_quantity": _number(accepted),
        "receipt_status": status,
        "billed_minus_accepted": _number(_variance(billed, accepted)),
        "receipt_is_partial": accepted < ordered if accepted is not None and ordered is not None else None,
    }


def _reconcile_line_group(
    po_item: PurchaseOrderItem, invoices: list[tuple[int, InvoiceItem]],
    currency_matches: bool, flags: list, po_index: int, receipt: ReceiptEvidence | None,
) -> list[dict]:
    label = f"PO line {po_index + 1}"
    ordered = po_item.quantity_ordered
    conversions = [_unit_ratio(item.unit, po_item.unit) for _, item in invoices]
    billed = [
        item.quantity * ratio
        if ratio is not None and item.quantity is not None and item.quantity >= ZERO else None
        for (_, item), ratio in zip(invoices, conversions)
    ]
    group_billed = sum(billed, ZERO) if all(quantity is not None for quantity in billed) else None
    known_billed = sum((quantity for quantity in billed if quantity is not None), ZERO)
    difference = _variance(group_billed, ordered)
    if ordered is not None and ordered >= ZERO and known_billed > ordered:
        quantity_status = "OVERBILL"
        _flag(flags, "ERROR", "QUANTITY_OVERBILL", f"{label} bills more than the ordered quantity.")
    elif difference is None or ordered < ZERO:
        quantity_status = "UNVERIFIED"
        _flag(flags, "WARNING", "QUANTITY_UNVERIFIED", f"{label} has missing quantities or incompatible units.")
    elif difference < ZERO:
        quantity_status = "PARTIAL"
        if receipt is None:
            _flag(flags, "WARNING", "PARTIAL_DELIVERY", f"{label} bills {group_billed} of {ordered} ordered {po_item.unit}.")
    else:
        quantity_status = "MATCH"

    receipt_check = (
        _compare_receipt(receipt, po_index, ordered, group_billed, known_billed, flags)
        if receipt is not None else {}
    )
    rows = []
    for (index, item), ratio, line_qty in zip(invoices, conversions, billed, strict=True):
        if _key(po_item.hsn) and _key(item.hsn) and _key(po_item.hsn) != _key(item.hsn):
            _flag(flags, "WARNING", "HSN_DIFFERENCE", f"Invoice line {index + 1} has a different HSN code.")
        price_comparable = currency_matches and ratio is not None
        expected = po_item.unit_price if price_comparable and po_item.unit_price is not None and po_item.unit_price >= ZERO else None
        actual = item.unit_price / ratio if price_comparable and item.unit_price is not None and item.unit_price >= ZERO else None
        price = _check_price(actual, expected, flags, f"Invoice line {index + 1}")
        statuses = (quantity_status, price["status"])
        if "OVERBILL" in statuses or "MISMATCH" in statuses or receipt_check.get("receipt_status") == "OVERBILL":
            status = "MISMATCH"
        elif price["status"] == "MATCH" and (
            (receipt is None and quantity_status == "MATCH")
            or (receipt_check.get("receipt_status") == "WITHIN_RECEIPT" and quantity_status in ("MATCH", "PARTIAL"))
        ):
            status = "FULL_MATCH"
        else:
            status = "PARTIAL_MATCH"
        rows.append({
            "invoice_index": index,
            "po_index": po_index,
            "po_description": po_item.description,
            "invoice_description": item.description,
            "quantity": {
                "po_ordered": _number(ordered), "invoice_billed": _number(line_qty),
                "total_billed_against_po_line": _number(group_billed),
                "variance": _number(difference), "variance_pct": _number(_percent(difference, ordered)),
                "status": quantity_status, "unit": po_item.unit,
                **receipt_check,
            },
            "unit_price": price,
            "line_status": status,
        })
    return rows


def reconcile(
    po: PurchaseOrder, invoice: Invoice, pairs: dict[int, int], suggestions: LineSuggestions | None = None,
    *, receipt: GoodsReceipt | None = None,
) -> dict:
    with localcontext() as context:
        context.prec = 48
        return _reconcile(po, invoice, pairs, suggestions, receipt)


def _reconcile(
    po: PurchaseOrder, invoice: Invoice, pairs: dict[int, int], suggestions: LineSuggestions | None,
    receipt: GoodsReceipt | None,
) -> dict:
    flags = []
    header, ref_matches, currency_matches = _header(po, invoice, flags)
    evidence = _verify_receipt(po, receipt, flags) if receipt is not None else None
    by_po = defaultdict(list)
    for invoice_index, po_index in pairs.items():
        by_po[po_index].append((invoice_index, invoice.items[invoice_index]))

    rows = []
    for po_index, lines in by_po.items():
        rows.extend(_reconcile_line_group(
            po.items[po_index], lines, currency_matches, flags, po_index, evidence,
        ))
    rows.sort(key=lambda row: row["invoice_index"])

    unmatched_po = [index for index in range(len(po.items)) if index not in by_po]
    unmatched_invoice = [index for index in range(len(invoice.items)) if index not in pairs]
    authorized_skus = {_key(item.sku) for item in po.items}
    if not po.items or not invoice.items:
        _flag(flags, "WARNING", "LINES_MISSING", "Both documents need line items for reconciliation.")
    if unmatched_po and receipt is None:
        _flag(flags, "WARNING", "UNMATCHED_PO_LINES", "Some purchase order lines have no verified invoice counterpart.")
    for index in unmatched_invoice:
        sku = _key(invoice.items[index].sku)
        if sku and authorized_skus and "" not in authorized_skus and sku not in authorized_skus:
            _flag(flags, "ERROR", "UNAUTHORIZED_ITEM", f"Invoice line {index + 1} has a product code absent from the PO.")
        else:
            _flag(flags, "WARNING", "UNVERIFIED_PAIR", f"Invoice line {index + 1} needs manual pairing.")

    # Carry over invoice arithmetic findings. HSN policy belongs to the separate invoice audit.
    for finding in validate_invoice(invoice).anomalies:
        if finding.type in {
            "MISSING_AMOUNT", "MISSING_LINE_AMOUNT", "MATH_MISMATCH",
            "LINE_SUBTOTAL_MISMATCH", "SUBTOTAL_MISMATCH", "LINE_GST_AMOUNT_MISMATCH",
        }:
            _flag(flags, finding.severity, finding.type, finding.message)

    subtotal_delta = _variance(invoice.subtotal, po.subtotal) if currency_matches else None
    total_delta = _variance(invoice.total, po.total) if currency_matches else None
    if po.subtotal is None or po.total is None:
        _flag(flags, "WARNING", "PO_TOTALS_UNVERIFIED", "The PO subtotal or total is missing.")
    for label, difference, baseline in (
        ("subtotal", subtotal_delta, po.subtotal), ("total", total_delta, po.total),
    ):
        if difference is not None and difference > 0 and difference * 100 > abs(baseline) * PRICE_MATCH:
            _flag(flags, "WARNING", "INVOICE_TOTAL_VARIANCE", f"Invoice {label} exceeds the PO {label} tolerance.")

    if any(flag["severity"] == "ERROR" for flag in flags):
        status, recommendation = "MISMATCH", "REJECT"
    elif flags:
        status, recommendation = "PARTIAL_MATCH", "HOLD_FOR_REVIEW"
    else:
        status, recommendation = "FULL_MATCH", "APPROVE"
    return {
        "matching_mode": "THREE_WAY" if receipt is not None else "TWO_WAY",
        "receipt": {
            "receipt_number": receipt.receipt_number,
            "po_number": receipt.po_number,
            "po_reference_status": evidence.reference_status,
            "matched_lines": evidence.matching_lines,
            "total_lines": len(receipt.items),
            "unmatched_lines": [index + 1 for index in evidence.unmatched_lines],
        } if receipt is not None else None,
        "match_status": status,
        "recommendation": recommendation,
        "po_number": po.po_number,
        "invoice_number": invoice.invoice_number,
        "po_number_in_invoice": ref_matches,
        "header": header,
        "line_items": rows,
        "overall_confidence": None,
        "line_coverage": {"verified": len(pairs), "invoice_lines": len(invoice.items)},
        "unmatched_po_items": [po.items[index].description or f"PO line {index + 1}" for index in unmatched_po],
        "unmatched_invoice_items": [invoice.items[index].description or f"Invoice line {index + 1}" for index in unmatched_invoice],
        "suggested_pairs": [
            {
                **pair,
                "po_description": po.items[pair["po_index"]].description,
                "invoice_description": invoice.items[pair["invoice_index"]].description,
            }
            for pair in _advisory_pairs(suggestions, unmatched_invoice, po, invoice)
        ],
        "financial": {
            "po_subtotal": _number(po.subtotal), "invoice_subtotal": _number(invoice.subtotal),
            "subtotal_variance": _number(subtotal_delta),
            "po_total": _number(po.total), "invoice_total": _number(invoice.total),
            "total_variance": _number(total_delta),
            "po_currency": po.currency, "invoice_currency": invoice.currency,
        },
        "flags": flags,
    }
