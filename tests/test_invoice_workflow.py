import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fitz
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from main import app
from utils.pdf_utils import validate_extractable_text
from utils.gemini import Generation


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr("main.settings.temp_dir", str(tmp_path))
    monkeypatch.setattr("main.settings.database_url", None)
    monkeypatch.setattr("main.settings.billing_ledger_path", tmp_path / "ledger" / "billing.sqlite3")
    monkeypatch.setattr("main.job_storage", {})
    with TestClient(app) as test_client:
        yield test_client


def make_pdf(text_on_second_page=True, label="Example invoice with enough text for the parser."):
    with fitz.open() as document:
        document.new_page()
        page = document.new_page()
        if text_on_second_page:
            page.insert_text((50, 50), label)
        return document.tobytes()


def test_text_probe_accepts_blank_cover(tmp_path):
    path = tmp_path / "cover.pdf"
    path.write_bytes(make_pdf())
    assert validate_extractable_text(path) == (True, "PyMuPDF")


def test_upload_keeps_incomplete_extraction_available_for_review(client):
    response = Generation(json.dumps({"subtotal": 100, "total": None}), "offline-model", 128)
    with patch("nodes.llm.generate") as model:
        model.return_value = response
        upload = client.post("/upload", files={"file": ("cover.pdf", make_pdf(), "application/pdf")})
    assert upload.status_code == 200
    model.assert_called_once()
    job_id = upload.json()["job_id"]
    assert client.get(f"/status/{job_id}").json()["status"] == "COMPLETED"
    result = client.get(f"/result/{job_id}").json()
    assert result["extracted_data"]["validation"]["status"] == "NEEDS_REVIEW"
    assert result["metrics"]["llm_model"] == "offline-model"
    assert result["metrics"]["tokens_used"] == 128
    assert result["metrics"]["cost_estimate"] is None

    with patch("main.generate_and_save_profile") as learn:
        correction = client.post("/learn-from-correction", json={
            "job_id": job_id,
            "corrected_data": {"seller_gstin": "07AAKCC1645G1ZN", "subtotal": 100},
        })
        assert correction.status_code == 422
        assert correction.json()["detail"]["validation"]["status"] == "NEEDS_REVIEW"
        learn.assert_not_called()


def test_textless_pdf_fails_before_model_call(client):
    with patch("nodes.llm.generate") as model:
        upload = client.post(
            "/upload", files={"file": ("blank.pdf", make_pdf(False), "application/pdf")},
        )
    assert upload.status_code == 200
    job_id = upload.json()["job_id"]
    assert client.get(f"/status/{job_id}").json()["status"] == "FAILED"
    model.assert_not_called()


def test_excel_contains_review_status_and_preserves_values(client):
    response = client.post("/save-invoice-excel", json={
        "seller_gstin": "07AAKCC1645G1ZN", "subtotal": "100", "cess": "0",
        "items": [{
            "hsn": "0101", "quantity": "1.25", "unit_price": "80", "subtotal": "100", "tax_rate": "0",
        }],
    })
    assert response.status_code == 200
    workbook = load_workbook(io.BytesIO(response.content))
    assert workbook["Validation"]["B1"].value == "NEEDS_REVIEW"
    rows = list(workbook["Invoice"].values)
    assert any(row[:2] == ("Seller GSTIN:", "07AAKCC1645G1ZN") for row in rows)
    line = next(row for row in rows if row[5] == "0101")
    assert line[2] == 1.25
    assert line[7] == 0


def test_invalid_payload_rejected_at_api_boundary(client):
    response = client.post("/save-invoice-excel", json={"subtotal": "unreadable"})
    assert response.status_code == 422


def test_save_uses_validated_decimal_values_and_saves_audit_report(client):
    manager = SimpleNamespace(guardar_factura=AsyncMock(return_value=42))
    with patch("main.db_manager", manager):
        response = client.post("/save-invoice", json={
            "_filename": "invoice.pdf", "subtotal": "100", "igst": "18.00", "total": "0",
        })
    assert response.status_code == 200
    assert response.json()["validation"]["status"] == "FAILED"
    invoice, filename = manager.guardar_factura.await_args.args
    assert filename == "invoice.pdf"
    assert str(invoice["igst"]) == "18.00"
    assert invoice["validation"]["status"] == "FAILED"


def test_match_api_returns_verified_split_overbill(client, monkeypatch):
    monkeypatch.setattr("main.match_job_storage", {})
    po = {
        "po_number": "PO-42", "vendor_gstin": "07AAKCC1645G1ZN", "buyer_gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": 500, "total": 500,
        "items": [{"sku": "A42", "unit": "pcs", "quantity_ordered": 5, "unit_price": 100}],
    }
    invoice = {
        "po_number": "PO-42", "seller_gstin": "07AAKCC1645G1ZN", "gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": 600, "total": 600,
        "items": [{"sku": "A42", "unit": "pcs", "quantity": 3, "unit_price": 100, "subtotal": 300}] * 2,
    }
    pdf = make_pdf()
    with patch("nodes.match_structurer.generate") as gemini:
        gemini.side_effect = [
            Generation(json.dumps(document), "offline-model", 0) for document in (po, invoice)
        ]
        upload = client.post("/match", files={
            "po_file": ("po.pdf", pdf, "application/pdf"),
            "invoice_file": ("invoice.pdf", pdf, "application/pdf"),
        })
    assert upload.status_code == 200
    assert gemini.call_count == 2
    job = upload.json()["job_id"]
    status = client.get(f"/match-status/{job}").json()
    assert status["status"] == "COMPLETED"
    assert status["recommendation"] == "REJECT"
    assert status["line_coverage"]["verified"] == 2
    assert status["matching_mode"] == "TWO_WAY"
    result = client.get(f"/match-result/{job}").json()["matching_result"]
    assert result["line_items"][0]["quantity"]["total_billed_against_po_line"] == 6
    assert "QUANTITY_OVERBILL" in {flag["code"] for flag in result["flags"]}


@pytest.mark.parametrize(("billed", "recommendation"), [(3, "APPROVE"), (4, "REJECT")])
def test_match_api_checks_receipt_limits(client, monkeypatch, tmp_path, billed, recommendation):
    monkeypatch.setattr("main.match_job_storage", {})
    po = {
        "po_number": "PO-42", "vendor_gstin": "07AAKCC1645G1ZN", "buyer_gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": 500, "total": 500,
        "items": [{"sku": "A42", "unit": "pcs", "quantity_ordered": 5, "unit_price": 100}],
    }
    invoice = {
        "invoice_number": "INV-1", "po_number": "PO-42", "seller_gstin": "07AAKCC1645G1ZN", "gstin": "29AAKCC1645G1ZN",
        "currency": "INR", "subtotal": billed * 100, "total": billed * 100,
        "items": [{"sku": "A42", "unit": "pcs", "quantity": billed, "unit_price": 100, "subtotal": billed * 100}],
    }
    receipt = {
        "receipt_number": "GRN-12", "po_number": "PO-42",
        "items": [{"sku": "A42", "unit": "pcs", "quantity_received": 3}],
    }
    pdf = make_pdf()
    with patch("nodes.match_structurer.generate") as gemini:
        gemini.side_effect = [
            Generation(json.dumps(document), "offline-model", 0) for document in (po, invoice, receipt)
        ]
        upload = client.post("/match", files={
            "po_file": ("po.pdf", pdf, "application/pdf"),
            "invoice_file": ("invoice.pdf", pdf, "application/pdf"),
            "receipt_file": ("receipt.pdf", pdf, "application/pdf"),
        })
    assert upload.status_code == 200
    assert gemini.call_count == 3
    assert upload.json()["matching_mode"] == "THREE_WAY"
    job = upload.json()["job_id"]
    status = client.get(f"/match-status/{job}").json()
    assert status["status"] == "COMPLETED"
    assert status["recommendation"] == recommendation
    assert status["receipt_filename"] == "receipt.pdf"
    result = client.get(f"/match-result/{job}").json()
    assert result["receipt_data"]["receipt_number"] == "GRN-12"
    assert result["matching_result"]["line_items"][0]["quantity"]["accepted_quantity"] == 3
    assert result["job_metadata"]["matching_mode"] == "THREE_WAY"
    assert {path.name for path in tmp_path.iterdir()} == ({"ledger"} if billed == 3 else set())


def test_textless_receipt_fails_three_way_job_and_cleans_uploads(client, monkeypatch, tmp_path):
    monkeypatch.setattr("main.match_job_storage", {})
    pdf = make_pdf()
    with patch("nodes.match_structurer.generate") as model:
        upload = client.post("/match", files={
            "po_file": ("po.pdf", pdf, "application/pdf"),
            "invoice_file": ("invoice.pdf", pdf, "application/pdf"),
            "receipt_file": ("receipt.pdf", make_pdf(False), "application/pdf"),
        })
    assert upload.status_code == 200
    status = client.get(f"/match-status/{upload.json()['job_id']}").json()
    assert status["status"] == "FAILED"
    assert "Goods receipt" in status["error"]
    assert status["matching_mode"] == "THREE_WAY"
    assert list(tmp_path.iterdir()) == []
    model.assert_not_called()


def test_match_api_preserves_ledger_across_jobs(client, monkeypatch):
    from tests.test_line_matcher import documents, goods_receipt, update_line

    monkeypatch.setattr("main.match_job_storage", {})
    po, _ = documents()
    receipt = goods_receipt(5)
    po_pdf = make_pdf(label="PO-42 sample purchase order document")
    receipt_pdf = make_pdf(label="GRN-12 sample goods receipt note")

    def submit(number, quantity):
        _, invoice = documents()
        invoice["invoice_number"] = number
        update_line(invoice, quantity=quantity)
        pdf = make_pdf(label=f"Invoice {number} with {quantity} units billed")
        with patch("nodes.match_structurer.generate") as gemini:
            gemini.side_effect = [
                Generation(json.dumps(document), "offline-model", 0) for document in (po, invoice, receipt)
            ]
            response = client.post("/match", files={
                "po_file": ("po.pdf", po_pdf, "application/pdf"),
                "invoice_file": ("invoice.pdf", pdf, "application/pdf"),
                "receipt_file": ("receipt.pdf", receipt_pdf, "application/pdf"),
            })
        assert response.status_code == 200
        job = response.json()["job_id"]
        result = client.get(f"/match-result/{job}")
        assert result.status_code == 200
        return result.json()["matching_result"]

    assert submit("INV-1", 2)["billing_recorded"]
    duplicate = submit("INV-1", 2)
    assert duplicate["recommendation"] == "REJECT"
    assert "DUPLICATE_INVOICE" in {flag["code"] for flag in duplicate["flags"]}
    second = submit("INV-2", 3)
    assert second["billing_recorded"]
    assert second["line_items"][0]["quantity"]["previously_billed_against_receipt"] == 2
    overbill = submit("INV-3", 1)
    assert overbill["recommendation"] == "REJECT"
    assert overbill["line_items"][0]["line_status"] == "MISMATCH"
    assert overbill["line_items"][0]["quantity"]["remaining_receipt_before_invoice"] == 0
