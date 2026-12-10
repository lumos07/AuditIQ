# AuditIQ — AI-Powered Invoice Intelligence Platform

An end-to-end AI pipeline that extracts structured data from Indian GST invoice PDFs using Gemini, detects anomalies, reconciles purchase orders against invoices, and automatically learns vendor-specific rules via HITL — backed by FastAPI and LangGraph.

## What it does

- Validates and reads invoice PDFs (up to 10 MB).
- Extracts text using PyMuPDF → pdfplumber → PyPDF2 (automatic fallback chain).
- Detects the seller's GSTIN and looks up any previously learned extraction rules for that vendor.
- Sends cleaned text to Google Gemini (`gemini-3.5-flash-lite` by default) with a structured prompt tuned for Indian GST invoices.
- Returns JSON with: customer GSTIN, seller GSTIN, seller FSSAI, customer name/address, place of supply, line items (with HSN codes), CGST/SGST/IGST/cess, and total.
- **Self-learning vendor profiles**: on first encounter with a new vendor, the pipeline generates concise extraction rules from the result and stores them in a local knowledge base (`data/vendor_profiles.json`). Subsequent invoices from the same vendor are parsed with those rules injected into the prompt.
- **Human-in-the-loop (HITL) correction**: a `/learn-from-correction` endpoint lets the frontend submit manually corrected data, which triggers profile regeneration in the background.
- Allows downloading an Excel file with results and optionally saving to PostgreSQL.

## Three-way reconciliation

Upload a purchase order, an invoice, and a goods receipt PDF in the PO
Reconciliation tab. The receipt must identify its linked PO. Python compares
the aggregate billed quantity against both the ordered quantity and the
accepted receipt quantity for each PO line. A partial receipt can clear its
matching invoice when billing stays within both limits and the other checks
pass. Explicitly rejected units do not count as accepted. Missing or ambiguous
receipt evidence requires review. The unit-price thresholds remain 2% for
review and 5% for rejection.

The browser sends `po_file`, `invoice_file`, and `receipt_file` to `POST /match`.
Existing API clients that omit `receipt_file` receive a result labeled
`TWO_WAY`. An invoice that passes three-way matching consumes capacity in a local SQLite
ledger. Later invoices are checked against remaining quantities on both the
receipt and the PO. An invoice number is required for approval. The ledger
matches duplicates by supplier GSTIN and invoice number or identical invoice
PDF. It preserves the first approved PO and receipt quantities for each
identifier. Changed documents go to review.

The ledger defaults to `./billing-data/ledger.sqlite3`. Set
`BILLING_LEDGER_PATH` to use another path. For Docker, mount a persistent volume
at `/app/billing-data` to retain allocations across container replacements.
Use one shared ledger per deployment. Only approved three-way submissions
consume capacity automatically. Backfill earlier approvals before processing
new invoices against those receipts.

### Backfill historical approvals

Prepare a JSON manifest from your approval records. Each entry needs a historical
approval reference, the structured PO, invoice, and receipt, and the original
invoice and receipt PDFs. Relative PDF paths are resolved from the manifest
directory. The importer uses reviewed quantities from the manifest and runs
offline. It can also use the `po_data`, `invoice_data`, and `receipt_data`
objects from a saved reconciliation result as the starting point for those
three fields.

```json
{
  "version": 1,
  "approvals": [
    {
      "approval_reference": "AP-2026-041",
      "invoice_pdf": "invoice-41.pdf",
      "receipt_pdf": "grn-12.pdf",
      "po": {
        "po_number": "PO-42",
        "vendor_gstin": "07AAKCC1645G1ZN",
        "buyer_gstin": "29AAKCC1645G1ZN",
        "items": [{"sku": "A42", "unit": "pcs", "quantity_ordered": 5}]
      },
      "invoice": {
        "invoice_number": "INV-41",
        "po_number": "PO-42",
        "seller_gstin": "07AAKCC1645G1ZN",
        "gstin": "29AAKCC1645G1ZN",
        "items": [{"sku": "A42", "unit": "pcs", "quantity": 2}]
      },
      "receipt": {
        "receipt_number": "GRN-12",
        "po_number": "PO-42",
        "items": [{"sku": "A42", "unit": "pcs", "quantity_accepted": 5}]
      }
    }
  ]
}
```

Run from the project directory, with the same ledger configuration as the app.

```bash
python -m utils.backfill_billing approvals.json --dry-run
python -m utils.backfill_billing approvals.json
```

An identical replay is counted as already recorded. Conflicting invoice or
document data rolls back the entire batch. Previously approved overages are
reported and retained so the consumed quantities stay visible to future
matches. Use this command only with authoritative approval records.

## Deploy on Render

Put the project in a private GitHub repository and connect it to a Render
Blueprint using the included `render.yaml`. Use the Render secret inputs for
`GEMINI_API_KEY` and a strong `ACCESS_PASSWORD`. The browser username is
`auditiq`. The password protects the UI, invoice jobs, and API routes.

AuditIQ defaults to `gemini-3.5-flash-lite`; set `LLM_MODEL` only if you want
another model. A Free Tier Gemini project is suitable for synthetic or
redacted demo invoices, subject to its API quota. The deployment's `/ready`
check covers app startup; submit a demo invoice to verify your Gemini key,
model access, and end-to-end extraction.

The Blueprint uses one paid Docker web service with a persistent disk mounted
at `/app/billing-data`. The SQLite billing ledger and learned vendor profiles
are stored there. Optional PostgreSQL invoice storage is separate. Keep one
application worker because active jobs are tracked in process memory.

For an existing deployment, migrate the existing SQLite ledger or import
historical approvals into the deployed ledger before accepting new invoices
against those receipts. Run the backfill from the service shell using the
same `BILLING_LEDGER_PATH`. Verify `GET /ready` returns HTTP 200 and an
unauthenticated request to `/app/` returns HTTP 401.

## Tech Stack

- **Backend**: FastAPI, Uvicorn
- **Orchestration**: LangGraph (`StateGraph` + `MemorySaver`)
- **LLM**: Google Gemini (`google-genai`)
- **PDF**: PyMuPDF (fitz), pdfplumber, PyPDF2
- **Data/Validation**: Pydantic v2, pydantic-settings
- **DB**: asyncpg (PostgreSQL) — optional
- **Excel**: openpyxl
- **Frontend**: Vanilla HTML/CSS/JS
- **Container**: Docker (multi-stage, non-root user)
- **Tests**: pytest

## Architecture and Pipeline Flow

File: `pipeline.py` (LangGraph `StateGraph`)

Sequential node flow:
```
document_ingestion → text_extraction → text_cleaning → vendor_router → llm → profile_builder → END
```

### Nodes (`nodes/`)

| Node | File | Responsibility |
|---|---|---|
| 1. Ingestion | `ingestion.py` | Validates PDF existence, size, integrity, and extractable text. Stores metadata in state. |
| 2. Extraction | `extraction.py` | Extracts text from up to 10 pages using the method identified in node 1. |
| 3. Cleaning | `cleaning.py` | Uppercases and normalises whitespace; records cleaning metrics. |
| 4. Vendor Router | `vendor_router.py` | Extracts seller GSTIN from text; loads matching rules from the knowledge base. |
| 5. LLM | `llm.py` | Calls Gemini with the extraction prompt (+ vendor rules if known). Parses JSON response. |
| 6. Profile Builder | `profile_builder.py` | For new vendors: calls Gemini to generate concise rules from the result and saves them. |

## Pipeline State

Main model: `models/state.py` (Pydantic v2)

| Field | Sub-fields |
|---|---|
| `document_info` | `file_path`, `filename`, `file_size` |
| `text_content` | `raw_text`, `cleaned_text` |
| `processing_control` | `processing_stage`, `status` (PROCESSING / COMPLETED / FAILED) |
| `metrics` | `tokens_used`, `processing_time`, `cost_estimate`, `llm_model` |
| `quality` | `confidence_score`, `completeness_score` |
| `logging` | `messages`, `errors`, `warnings`, `debug_info` |
| `extracted_data` | Dict with Gemini result (customer, items, taxes, total) |
| `vendor_rules` | Injected extraction rules for known vendors |
| `is_new_vendor` | Whether the vendor GSTIN was seen for the first time |

## API (FastAPI)

File: `main.py`

| Method | Endpoint | Description |
|---|---|---|
| POST | `/upload` | Upload PDF. Returns `job_id`. Processing runs in background. |
| GET | `/status/{job_id}` | Job status: PENDING / PROCESSING / COMPLETED / FAILED. |
| GET | `/result/{job_id}` | Full extraction result when COMPLETED. |
| POST | `/learn-from-correction` | Submit corrected data to trigger HITL vendor profile update. |
| POST | `/save-invoice` | Save invoice to PostgreSQL (requires DB). |
| POST | `/save-invoice-excel` | Generate and download Excel. |
| GET | `/invoices` | List saved invoices with pagination (requires DB). |
| GET | `/facturas/{id}` | Fetch a specific invoice with items (requires DB). |
| GET | `/health` | Health check (DB connectivity + active jobs). |
| GET | `/knowledge-base` | Inspect vendor knowledge base contents. |
| GET | `/system-metrics` | Token savings and vendor mastery stats. |
| GET | `/jobs` | List recent processing jobs (debugging). |
| DELETE | `/jobs/{job_id}` | Remove a job from memory. |

> **Note**: the app starts successfully without a database configured. DB-dependent endpoints return `503` if `DATABASE_URL` is not set.

## Requirements and Configuration

### Prerequisites
- Python 3.11+
- Google Gemini API key (get one at [aistudio.google.com](https://aistudio.google.com))
- PostgreSQL (optional)

### Minimum `.env`
```env
GEMINI_API_KEY=your-gemini-api-key-here
# DATABASE_URL=postgresql://user:pass@host:5432/dbname  # optional
```

See `.env.example` for all available settings.

## Local Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Open [the local AuditIQ app](http://localhost:8000/app/) in a browser.

## Running Tests

```powershell
pip install pytest httpx
pytest tests/ -v
```

## Docker

```powershell
docker build -t invoice-parser:latest .
docker run -e GEMINI_API_KEY=your-key -p 8000:8000 invoice-parser:latest
```

To enable the database:
```powershell
docker run -e GEMINI_API_KEY=your-key -e DATABASE_URL=postgresql://user:pass@host:5432/dbname -p 8000:8000 invoice-parser:latest
```

## Folder Structure

```
.
├── main.py                 # FastAPI app and all endpoints
├── pipeline.py             # LangGraph orchestration
├── database.py             # Async PostgreSQL manager (optional)
├── models/
│   ├── state.py            # Pydantic PipelineState and sub-models
│   ├── settings.py         # pydantic-settings config (reads .env)
│   └── prompts.py          # Gemini prompt templates
├── nodes/
│   ├── ingestion.py        # Node 1: PDF validation
│   ├── extraction.py       # Node 2: Text extraction
│   ├── cleaning.py         # Node 3: Text normalisation
│   ├── vendor_router.py    # Node 4: GSTIN detection + KB lookup
│   ├── llm.py              # Node 5: Gemini extraction
│   └── profile_builder.py  # Node 6: New-vendor rule generation
├── utils/
│   ├── pdf_utils.py        # PDF extraction helpers
│   ├── api_utils.py        # Upload validation and temp file management
│   ├── excel_utils.py      # Excel generation
│   └── vendor_kb.py        # JSON-based vendor knowledge base
├── data/
│   └── vendor_profiles.json  # Persisted vendor extraction rules
├── tests/
│   ├── test_state.py         # PipelineState unit tests
│   ├── test_api_utils.py     # Upload validation unit tests
│   ├── test_vendor_kb.py     # Knowledge base unit tests
│   ├── test_prompts.py       # Prompt generation unit tests
│   └── test_vendor_router.py # GSTIN regex unit tests
├── frontend/               # Vanilla HTML/JS/CSS UI
├── requirements.txt
├── Dockerfile
└── .env.example
```

## Limitations and Known Constraints

- Up to 10 pages are extracted per PDF (configurable via `max_pages` in `extraction.py`).
- Image-based (scanned) PDFs fail with a clear error. Adding OCR (Tesseract) or using Gemini Vision would fix this.
- `job_storage` is an in-memory dict — jobs are lost on restart. A Redis or DB-backed store is the natural next step for production.
- Vendor profiles are stored in a local JSON file; for multi-instance deployments this should move to a shared store.

## API Usage Examples

### Upload an invoice
```bash
curl -X POST "http://localhost:8000/upload" -F "file=@invoice.pdf"
# → {"job_id": "abc-123", "status": "PENDING", ...}
```

### Poll for completion
```bash
curl "http://localhost:8000/status/abc-123"
# → {"status": "COMPLETED", "result_available": true}
```

### Fetch result
```bash
curl "http://localhost:8000/result/abc-123"
```

```json
{
  "extracted_data": {
    "gstin": "09AAKCC1645G1ZN",
    "seller_gstin": "07AAKCC1645G1ZN",
    "customer_name": "Saurav Kumar",
    "items": [{"description": "Widget A", "hsn": "84713010", "quantity": 2, "unit_price": 500.00, "subtotal": 1000.00}],
    "subtotal": 1000.00,
    "cgst": 90.00,
    "sgst": 90.00,
    "igst": null,
    "total": 1180.00
  },
  "metrics": {"tokens_used": 1420, "processing_time": 3.2, "cost_estimate": null}
}
```


## Author

**Saurav Kumar** — Built as a portfolio project showcasing LangGraph pipelines, Gemini AI integration, anomaly detection, and HITL learning.

## License

Personal learning project by Saurav Kumar. Free to use for educational purposes.
