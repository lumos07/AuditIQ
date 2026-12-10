"""Unit tests for API utility functions (PDF validation and temp file saving)."""

import pytest
import io
from pathlib import Path
from unittest.mock import MagicMock
from fastapi import HTTPException

from utils.api_utils import validate_pdf, save_temp_file


def _make_upload_file(filename: str, content: bytes) -> MagicMock:
    mock = MagicMock()
    mock.filename = filename
    mock.file = io.BytesIO(content)
    return mock


VALID_PDF_CONTENT = b"%PDF-1.4 fake pdf content for testing purposes"


class TestValidatePdf:
    def test_valid_pdf_returns_content(self):
        upload = _make_upload_file("invoice.pdf", VALID_PDF_CONTENT)
        result = validate_pdf(upload, max_size_mb=10)
        assert result == VALID_PDF_CONTENT

    def test_missing_filename_raises_400(self):
        upload = _make_upload_file("", VALID_PDF_CONTENT)
        upload.filename = None
        with pytest.raises(HTTPException) as exc:
            validate_pdf(upload, max_size_mb=10)
        assert exc.value.status_code == 400

    def test_non_pdf_extension_raises_400(self):
        upload = _make_upload_file("invoice.docx", VALID_PDF_CONTENT)
        with pytest.raises(HTTPException) as exc:
            validate_pdf(upload, max_size_mb=10)
        assert exc.value.status_code == 400

    def test_file_too_large_raises_413(self):
        large_content = b"%PDF" + b"x" * (2 * 1024 * 1024)  # 2 MB
        upload = _make_upload_file("invoice.pdf", large_content)
        with pytest.raises(HTTPException) as exc:
            validate_pdf(upload, max_size_mb=1)
        assert exc.value.status_code == 413

    def test_invalid_pdf_magic_bytes_raises_400(self):
        upload = _make_upload_file("invoice.pdf", b"notapdf content here")
        with pytest.raises(HTTPException) as exc:
            validate_pdf(upload, max_size_mb=10)
        assert exc.value.status_code == 400

    def test_uppercase_pdf_extension_accepted(self):
        upload = _make_upload_file("INVOICE.PDF", VALID_PDF_CONTENT)
        result = validate_pdf(upload, max_size_mb=10)
        assert result == VALID_PDF_CONTENT


class TestSaveTempFile:
    def test_creates_file_in_temp_dir(self, tmp_path):
        content = b"test content"
        saved = save_temp_file(content, "test.pdf", tmp_path)
        assert saved.exists()

    def test_saved_file_has_correct_content(self, tmp_path):
        content = b"%PDF-file-content"
        saved = save_temp_file(content, "invoice.pdf", tmp_path)
        assert saved.read_bytes() == content

    def test_filename_contains_original_name(self, tmp_path):
        saved = save_temp_file(b"content", "my_invoice.pdf", tmp_path)
        assert "my_invoice.pdf" in saved.name

    def test_creates_temp_dir_if_missing(self, tmp_path):
        new_dir = tmp_path / "nested" / "temp"
        save_temp_file(b"content", "x.pdf", new_dir)
        assert new_dir.exists()

    def test_unique_filenames_for_same_original(self, tmp_path):
        p1 = save_temp_file(b"a", "invoice.pdf", tmp_path)
        p2 = save_temp_file(b"b", "invoice.pdf", tmp_path)
        assert p1 != p2
