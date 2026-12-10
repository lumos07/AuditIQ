"""Import reviewed historical approvals into the live billing ledger."""

import argparse
import json
import sqlite3
import sys
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from models.billing_settings import BillingSettings
from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.purchase_order import PurchaseOrder
from utils.billing_ledger import (
    BillingClaim,
    build_claim,
    find_duplicate,
    insert_claim,
    ledger_transaction,
    prior_allocations,
    same_allocation,
    snapshot_conflicts,
)


class HistoricalApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    po: PurchaseOrder
    invoice: Invoice
    receipt: GoodsReceipt
    invoice_pdf: Path
    receipt_pdf: Path


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    approvals: list[HistoricalApproval] = Field(min_length=1)


def _checked_pdf(base: Path, path: Path) -> Path:
    resolved = base / path
    with resolved.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError(f"File does not have a PDF header: {path}")
    return resolved


def _historical_overages(connection: sqlite3.Connection, claim: BillingClaim) -> list[dict]:
    prior = prior_allocations(connection, claim.po_id, claim.receipt_id)
    found = []
    for line in claim.lines:
        if line.billed <= 0:
            continue
        po_total, receipt_total = prior.get(line.line_key, (Decimal("0"), Decimal("0")))
        for scope, billed, limit in (
            ("PO", po_total + line.billed, line.ordered),
            ("RECEIPT", receipt_total + line.billed, line.accepted),
        ):
            if billed > limit:
                found.append({
                    "po_line": line.po_index + 1, "scope": scope,
                    "cumulative_billed": str(billed), "quantity_limit": str(limit),
                })
    return found


def import_manifest(path: Path, ledger_path: Path, *, dry_run: bool = False) -> dict:
    manifest = Manifest.model_validate_json(path.read_bytes())
    imported = already_recorded = 0
    overages = []
    with localcontext() as context:
        context.prec = 48
        claims = []
        for index, approval in enumerate(manifest.approvals, start=1):
            try:
                claim = build_claim(
                    _checked_pdf(path.parent, approval.invoice_pdf), _checked_pdf(path.parent, approval.receipt_pdf),
                    approval.po, approval.invoice, approval.receipt,
                )
            except (ValueError, OSError) as exc:
                raise ValueError(f"Approval {index}: {exc}") from exc
            claims.append((index, approval.approval_reference, claim))

        with ledger_transaction(ledger_path, dry_run=dry_run) as connection:
            for index, reference, claim in claims:
                conflicts = snapshot_conflicts(connection, claim)
                if conflicts:
                    raise ValueError(f"Approval {index}: " + " ".join(message for _, message in conflicts))
                duplicates = find_duplicate(connection, claim)
                if duplicates:
                    if not same_allocation(connection, claim, duplicates):
                        raise ValueError(f"Approval {index}: the invoice identity or PDF conflicts with an existing allocation.")
                    already_recorded += 1
                    continue

                for overage in _historical_overages(connection, claim):
                    overages.append({"approval_index": index, **overage})
                insert_claim(connection, claim)
                connection.execute(
                    "INSERT INTO historical_approvals (invoice, approval_reference) VALUES (?, ?)",
                    (claim.invoice_id, reference),
                )
                imported += 1

    return {
        "dry_run": dry_run, "would_import" if dry_run else "imported": imported,
        "already_recorded": already_recorded, "historical_overages": overages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="JSON manifest of approved invoices and supporting documents")
    parser.add_argument("--ledger", type=Path, help="Override the application's BILLING_LEDGER_PATH")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying the ledger")
    args = parser.parse_args(argv)
    try:
        ledger_path = args.ledger if args.ledger is not None else BillingSettings().billing_ledger_path
        report = import_manifest(args.manifest, ledger_path, dry_run=args.dry_run)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        print(f"Import failed. Invalid fields: {fields}", file=sys.stderr)
        return 1
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
