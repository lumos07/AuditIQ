"""Extract PO, invoice, and goods receipt text using the PDF fallback chain."""
import logging
from pathlib import Path

from utils.pdf_utils import extract_with_pymupdf, extract_with_pdfplumber, extract_with_pypdf2
from models.matching_state import MatchingState

logger = logging.getLogger("MatchExtractor")

_MAX_PAGES = 10


def _extract_text(file_path: str) -> str:
    """Extract text from a PDF using the same fallback chain as the main pipeline."""
    path = Path(file_path)

    for extractor in (extract_with_pymupdf, extract_with_pdfplumber, extract_with_pypdf2):
        try:
            text, _ = extractor(path, _MAX_PAGES)
            if text and text.strip():
                return text.strip()
        except Exception as exc:
            logger.debug(f"{extractor.__name__} failed for {path.name}: {exc}")

    return ""


def match_extractor_node(state: MatchingState) -> MatchingState:
    state = state.set_stage("text_extraction")

    documents = [
        ("PO", state.po_file_path, state.po_filename, "po_text"),
        ("Invoice", state.invoice_file_path, state.invoice_filename, "invoice_text"),
    ]
    if state.receipt_file_path:
        documents.append(("Goods receipt", state.receipt_file_path, state.receipt_filename, "receipt_text"))

    for label, path, filename, field in documents:
        text = _extract_text(path)
        if not text:
            return state.add_error(f"No text extracted from {label} '{filename}'")
        setattr(state, field, text)
        state.add_message(f"{label} text: {len(text)} chars from {filename}")
    return state
