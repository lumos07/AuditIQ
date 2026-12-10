"""Atomically reserve receipt and purchase-order quantities for approved invoices."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal, localcontext
from pathlib import Path

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.purchase_order import PurchaseOrder
from utils.invoice_validation import GSTIN_PATTERN
from utils.po_reconciliation import BillingQuantity, billing_quantities

_SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_orders (
    identity TEXT PRIMARY KEY,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goods_receipts (
    identity TEXT PRIMARY KEY,
    purchase_order TEXT NOT NULL REFERENCES purchase_orders(identity),
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipt_documents (
    document_hash TEXT PRIMARY KEY,
    receipt TEXT NOT NULL REFERENCES goods_receipts(identity)
);
CREATE TABLE IF NOT EXISTS approved_invoices (
    identity TEXT PRIMARY KEY,
    document_hash TEXT NOT NULL UNIQUE,
    purchase_order TEXT NOT NULL REFERENCES purchase_orders(identity),
    receipt TEXT NOT NULL REFERENCES goods_receipts(identity)
);
CREATE TABLE IF NOT EXISTS historical_approvals (
    invoice TEXT PRIMARY KEY REFERENCES approved_invoices(identity),
    approval_reference TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS approved_invoices_purchase_order ON approved_invoices(purchase_order);
CREATE TABLE IF NOT EXISTS invoice_allocations (
    invoice TEXT NOT NULL REFERENCES approved_invoices(identity),
    po_line TEXT NOT NULL,
    quantity TEXT NOT NULL,
    PRIMARY KEY (invoice, po_line)
);
"""


def _identity(*fields: str) -> str:
    return json.dumps([" ".join(field.split()).casefold() for field in fields], separators=(",", ":"))


def _decimal_text(value: Decimal) -> str:
    return "0" if value == 0 else str(value.normalize())


def _pdf_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(lines: list[BillingQuantity], *, receipt: bool) -> str:
    return json.dumps({
        line.line_key: [
            line.unit_key[0], _decimal_text(line.unit_key[1]),
            _decimal_text(line.accepted if receipt else line.ordered),
        ]
        for line in lines
    }, sort_keys=True, separators=(",", ":"))


def _flag(report: dict, severity: str, code: str, message: str) -> None:
    report["flags"].append({"severity": severity, "code": code, "message": message})
    if severity == "ERROR":
        report.update(match_status="MISMATCH", recommendation="REJECT")
    elif report["recommendation"] != "REJECT":
        report.update(match_status="PARTIAL_MATCH", recommendation="HOLD_FOR_REVIEW")


def prior_allocations(connection: sqlite3.Connection, po_id: str, receipt_id: str) -> dict[str, tuple[Decimal, Decimal]]:
    rows = connection.execute(
        """SELECT a.po_line, a.quantity, i.receipt
           FROM invoice_allocations a JOIN approved_invoices i ON i.identity = a.invoice
           WHERE i.purchase_order = ?""",
        (po_id,),
    )
    totals = {}
    for key, quantity, receipt in rows:
        po_total, receipt_total = totals.get(key, (Decimal("0"), Decimal("0")))
        amount = Decimal(quantity)
        totals[key] = (po_total + amount, receipt_total + (amount if receipt == receipt_id else 0))
    return totals


def _report_balances(report: dict, lines: list[BillingQuantity], prior: dict) -> None:
    balances = {}
    for line in lines:
        po_billed, receipt_billed = prior.get(line.line_key, (Decimal("0"), Decimal("0")))
        po_remaining = line.ordered - po_billed
        receipt_remaining = line.accepted - receipt_billed
        po_overbill = line.billed > 0 and line.billed > po_remaining
        receipt_overbill = line.billed > 0 and line.billed > receipt_remaining
        balances[line.po_index] = {
            "previously_billed_against_po": float(po_billed),
            "previously_billed_against_receipt": float(receipt_billed),
            "remaining_po_before_invoice": float(po_remaining),
            "remaining_receipt_before_invoice": float(receipt_remaining),
            "billing_status": "OVERBILL" if po_overbill or receipt_overbill else "WITHIN_BALANCE",
        }
        if po_overbill:
            _flag(report, "ERROR", "CUMULATIVE_PO_OVERBILL",
                  f"PO line {line.po_index + 1} would reach {po_billed + line.billed} billed against {line.ordered} ordered.")
        if receipt_overbill:
            _flag(report, "ERROR", "CUMULATIVE_RECEIPT_OVERBILL",
                  f"PO line {line.po_index + 1} would reach {receipt_billed + line.billed} billed against {line.accepted} accepted.")

    for row in report["line_items"]:
        balance = balances[row["po_index"]]
        row["quantity"].update(balance)
        if balance["billing_status"] == "OVERBILL":
            row["line_status"] = "MISMATCH"


@dataclass(frozen=True)
class BillingClaim:
    invoice_id: str
    po_id: str
    receipt_id: str
    invoice_hash: str
    receipt_hash: str
    lines: list[BillingQuantity]

    def allocations(self) -> list[tuple[str, str]]:
        return sorted((line.line_key, _decimal_text(line.billed)) for line in self.lines if line.billed)


class BillingClaimError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def build_claim(
    invoice_pdf: Path, receipt_pdf: Path, po: PurchaseOrder, invoice: Invoice, receipt: GoodsReceipt,
) -> BillingClaim:
    number = (invoice.invoice_number or "").strip()
    if not number:
        raise BillingClaimError("INVOICE_NUMBER_MISSING", "An invoice number is required to check for duplicate billing.")
    buyer = (po.buyer_gstin or "").strip().upper()
    vendor = (po.vendor_gstin or "").strip().upper()
    po_number = (po.po_number or "").strip()
    receipt_number = (receipt.receipt_number or "").strip()
    if (
        not GSTIN_PATTERN.fullmatch(buyer) or not GSTIN_PATTERN.fullmatch(vendor)
        or buyer != (invoice.gstin or "").strip().upper()
        or vendor != (invoice.seller_gstin or "").strip().upper()
        or not po_number or _identity(po_number) != _identity(invoice.po_number or "")
        or not receipt_number
    ):
        raise BillingClaimError("BILLING_IDENTITY_UNVERIFIED", "Verify the supplier, buyer, PO reference, and receipt number.")

    lines = billing_quantities(po, invoice, receipt)
    if not lines:
        raise BillingClaimError(
            "BILLING_LINES_UNVERIFIED", "Billing requires unique PO lines, verified units, and known billed quantities.",
        )
    return BillingClaim(
        _identity(vendor, number), _identity(buyer, vendor, po_number), _identity(buyer, receipt_number),
        _pdf_digest(invoice_pdf), _pdf_digest(receipt_pdf), lines,
    )


@contextmanager
def ledger_transaction(path: Path, *, dry_run: bool = False):
    """Use the same write lock for the live path and historical imports."""
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:" if dry_run else path, timeout=15)) as connection:
        if dry_run and path.exists():
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as source:
                source.backup(connection)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(_SCHEMA)
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection


def find_duplicate(connection: sqlite3.Connection, claim: BillingClaim) -> list[tuple]:
    return connection.execute(
        """SELECT identity, document_hash, purchase_order, receipt
           FROM approved_invoices WHERE identity = ? OR document_hash = ?""",
        (claim.invoice_id, claim.invoice_hash),
    ).fetchall()


def snapshot_conflicts(connection: sqlite3.Connection, claim: BillingClaim) -> list[tuple[str, str]]:
    conflicts = []
    existing_po = connection.execute(
        "SELECT snapshot FROM purchase_orders WHERE identity = ?", (claim.po_id,),
    ).fetchone()
    existing_receipt = connection.execute(
        "SELECT purchase_order, snapshot FROM goods_receipts WHERE identity = ?", (claim.receipt_id,),
    ).fetchone()
    if existing_po and existing_po[0] != _snapshot(claim.lines, receipt=False):
        conflicts.append(("PO_CHANGED", "The PO lines or ordered quantities differ from the billing ledger."))
    if existing_receipt and existing_receipt != (claim.po_id, _snapshot(claim.lines, receipt=True)):
        conflicts.append(("RECEIPT_CHANGED", "This receipt is already recorded with a different PO or accepted quantities."))
    receipt_document = connection.execute(
        "SELECT receipt FROM receipt_documents WHERE document_hash = ?", (claim.receipt_hash,),
    ).fetchone()
    if receipt_document and receipt_document[0] != claim.receipt_id:
        conflicts.append(("RECEIPT_IDENTITY_CHANGED", "This receipt PDF is already linked to another receipt number."))
    return conflicts


def same_allocation(connection: sqlite3.Connection, claim: BillingClaim, duplicates: list[tuple]) -> bool:
    if duplicates != [(claim.invoice_id, claim.invoice_hash, claim.po_id, claim.receipt_id)]:
        return False
    prior_lines = connection.execute(
        "SELECT po_line, quantity FROM invoice_allocations WHERE invoice = ? ORDER BY po_line", (claim.invoice_id,),
    ).fetchall()
    prior_receipt = connection.execute(
        "SELECT receipt FROM receipt_documents WHERE document_hash = ?", (claim.receipt_hash,),
    ).fetchone()
    return (
        [(key, Decimal(quantity)) for key, quantity in prior_lines]
        == [(key, Decimal(quantity)) for key, quantity in claim.allocations()]
        and prior_receipt == (claim.receipt_id,)
    )


def insert_claim(connection: sqlite3.Connection, claim: BillingClaim) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO purchase_orders VALUES (?, ?)", (claim.po_id, _snapshot(claim.lines, receipt=False)),
    )
    connection.execute(
        "INSERT OR IGNORE INTO goods_receipts VALUES (?, ?, ?)",
        (claim.receipt_id, claim.po_id, _snapshot(claim.lines, receipt=True)),
    )
    connection.execute(
        "INSERT OR IGNORE INTO receipt_documents VALUES (?, ?)", (claim.receipt_hash, claim.receipt_id),
    )
    connection.execute(
        "INSERT INTO approved_invoices VALUES (?, ?, ?, ?)",
        (claim.invoice_id, claim.invoice_hash, claim.po_id, claim.receipt_id),
    )
    connection.executemany(
        "INSERT INTO invoice_allocations VALUES (?, ?, ?)",
        [(claim.invoice_id, key, amount) for key, amount in claim.allocations()],
    )


def record_billing(
    path: Path, invoice_pdf: Path, receipt_pdf: Path,
    po: PurchaseOrder, invoice: Invoice, receipt: GoodsReceipt, report: dict,
) -> None:
    """Update the report and commit capacity only for a successful three-way match."""
    report["billing_recorded"] = False
    if report["recommendation"] != "APPROVE":
        return

    with localcontext() as context:
        context.prec = 48
        try:
            claim = build_claim(invoice_pdf, receipt_pdf, po, invoice, receipt)
        except BillingClaimError as exc:
            _flag(report, "WARNING", exc.code, str(exc))
            return

        with ledger_transaction(path) as connection:
            if find_duplicate(connection, claim):
                _flag(report, "ERROR", "DUPLICATE_INVOICE", "This invoice number or PDF has already been approved for billing.")
                return
            conflicts = snapshot_conflicts(connection, claim)
            if conflicts:
                for code, message in conflicts:
                    _flag(report, "WARNING", code, message)
                return
            _report_balances(report, claim.lines, prior_allocations(connection, claim.po_id, claim.receipt_id))
            if report["recommendation"] == "APPROVE":
                insert_claim(connection, claim)
        report["billing_recorded"] = report["recommendation"] == "APPROVE"
