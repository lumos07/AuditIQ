import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from copy import deepcopy

import pytest

from models.goods_receipt import GoodsReceipt
from models.invoice import Invoice
from models.purchase_order import PurchaseOrder
from tests.test_line_matcher import documents, flag_codes, goods_receipt, update_line
from utils.backfill_billing import import_manifest
from utils.billing_ledger import record_billing
from utils.po_reconciliation import find_verified_pairs, reconcile


@pytest.fixture
def batch(tmp_path):
    manifests = tmp_path / "history"
    manifests.mkdir()
    ledger = tmp_path / "state" / "ledger.sqlite3"

    def approval(number, billed, *, accepted=5):
        po, invoice = documents()
        invoice["invoice_number"] = number
        update_line(invoice, quantity=billed)
        receipt = goods_receipt(accepted)
        invoice_pdf = manifests / f"{number}-{billed}.pdf"
        receipt_pdf = manifests / f"GRN-12-{accepted}.pdf"
        invoice_pdf.write_bytes(f"%PDF-1.7\nInvoice {number}, {billed} billed".encode())
        receipt_pdf.write_bytes(f"%PDF-1.7\nReceipt GRN-12, {accepted} accepted".encode())
        return {
            "approval_reference": f"AP/{number}", "po": po, "invoice": invoice, "receipt": receipt,
            "invoice_pdf": invoice_pdf.name, "receipt_pdf": receipt_pdf.name,
        }

    def manifest(*records):
        path = manifests / "approvals.json"
        path.write_text(json.dumps({"approvals": records}))
        return path

    def live(entry):
        po = PurchaseOrder.model_validate(entry["po"])
        invoice = Invoice.model_validate(entry["invoice"])
        receipt = GoodsReceipt.model_validate(entry["receipt"])
        report = reconcile(po, invoice, find_verified_pairs(po, invoice), receipt=receipt)
        record_billing(
            ledger, manifests / entry["invoice_pdf"], manifests / entry["receipt_pdf"],
            po, invoice, receipt, report,
        )
        return report

    return ledger, approval, manifest, live


def test_replaying_split_approvals_does_not_consume_capacity_twice(batch):
    ledger, approval, manifest, live = batch
    path = manifest(approval("OLD-1", 1), approval("OLD-2", 2))
    assert import_manifest(path, ledger)["imported"] == 2
    replay = import_manifest(path, ledger)
    assert replay["imported"] == 0
    assert replay["already_recorded"] == 2

    with closing(sqlite3.connect(ledger)) as connection:
        assert connection.execute("SELECT count(*) FROM invoice_allocations").fetchone() == (2,)
        assert connection.execute("SELECT count(*) FROM historical_approvals").fetchone() == (2,)

    result = live(approval("NEW-1", 2))
    assert result["billing_recorded"]
    assert result["line_items"][0]["quantity"]["previously_billed_against_receipt"] == 3
    assert flag_codes(live(approval("NEW-2", 1))) >= {"CUMULATIVE_RECEIPT_OVERBILL"}


def test_backfill_duplicate_is_also_rejected_by_live_reconciliation(batch):
    ledger, approval, manifest, live = batch
    entry = approval("OLD-1", 1)
    import_manifest(manifest(entry), ledger)
    assert flag_codes(live(entry)) == {"DUPLICATE_INVOICE"}


def test_backfill_recognizes_a_matching_live_approval(batch):
    ledger, approval, manifest, live = batch
    entry = approval("LIVE-1", 2)
    assert live(entry)["billing_recorded"]
    report = import_manifest(manifest(entry), ledger)
    assert report["imported"] == 0
    assert report["already_recorded"] == 1


def test_changed_quantity_with_same_identity_and_pdf_rolls_back_batch(batch):
    ledger, approval, manifest, live = batch
    original = approval("OLD-1", 1)
    import_manifest(manifest(original), ledger)
    changed = deepcopy(original)
    update_line(changed["invoice"], quantity=2)

    with pytest.raises(ValueError, match="Approval 2:.*conflicts"):
        import_manifest(manifest(approval("OLD-2", 2), changed), ledger)
    result = live(approval("NEW-1", 4))
    assert result["billing_recorded"]
    assert result["line_items"][0]["quantity"]["previously_billed_against_receipt"] == 1


def test_conflicting_receipt_snapshot_rejects_import(batch):
    ledger, approval, manifest, _ = batch
    import_manifest(manifest(approval("OLD-1", 1)), ledger)
    with pytest.raises(ValueError, match="different PO or accepted quantities"):
        import_manifest(manifest(approval("OLD-2", 1, accepted=4)), ledger)


def test_historical_overbill_is_kept_and_blocks_new_billing(batch):
    ledger, approval, manifest, live = batch
    path = manifest(approval("OLD-1", 3, accepted=4), approval("OLD-2", 2, accepted=4))
    report = import_manifest(path, ledger)
    assert report["imported"] == 2
    assert report["historical_overages"] == [
        {"approval_index": 2, "po_line": 1, "scope": "RECEIPT", "cumulative_billed": "5", "quantity_limit": "4"}
    ]
    replay = import_manifest(path, ledger)
    assert replay["already_recorded"] == 2
    result = live(approval("NEW-1", 1, accepted=4))
    assert result["recommendation"] == "REJECT"
    assert result["line_items"][0]["quantity"]["previously_billed_against_receipt"] == 5


def test_dry_run_simulates_new_approvals_and_duplicates_without_writing(batch):
    ledger, approval, manifest, _ = batch
    first = approval("OLD-1", 1)
    dry = import_manifest(manifest(first, first), ledger, dry_run=True)
    assert dry["would_import"] == dry["already_recorded"] == 1
    assert not ledger.parent.exists()
    import_manifest(manifest(first), ledger)
    before = ledger.read_bytes()
    preview = import_manifest(manifest(first, approval("OLD-2", 2)), ledger, dry_run=True)
    assert preview["would_import"] == preview["already_recorded"] == 1
    assert ledger.read_bytes() == before


def test_missing_provenance_and_mismatched_po_links_are_rejected(batch):
    ledger, approval, manifest, _ = batch
    entry = approval("OLD-1", 1)
    entry["invoice"]["po_number"] = "OTHER-PO"
    with pytest.raises(ValueError, match="Verify the supplier, buyer, PO reference, and receipt number"):
        import_manifest(manifest(entry), ledger)
    del entry["approval_reference"]
    with pytest.raises(ValueError, match="approval_reference"):
        import_manifest(manifest(entry), ledger)
    assert not ledger.exists()


def test_cli_uses_configured_ledger_without_gemini_key(batch):
    ledger, approval, manifest, _ = batch
    path = manifest(approval("OLD-1", 1))
    environment = dict(os.environ, BILLING_LEDGER_PATH=str(ledger))
    environment.pop("GEMINI_API_KEY", None)
    command = [sys.executable, "-m", "utils.backfill_billing", str(path)]
    for expected in (1, 0):
        run = subprocess.run(command, env=environment, capture_output=True, text=True, check=True)
        assert json.loads(run.stdout)["imported"] == expected
