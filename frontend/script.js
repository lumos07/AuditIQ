/* ═══════════════════════════════════════════════════════════
   GLOBAL STATE
═══════════════════════════════════════════════════════════ */
const API = new URL(document.currentScript.src).pathname === '/script.js' ? '/api' : '';
let operatorAuthorization = '';

function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers);
  if (operatorAuthorization) headers.set('Authorization', operatorAuthorization);
  return fetch(`${API}${path}`, { ...options, headers });
}
let currentJobId      = null;
let pollingInterval   = null;
let statusTimeout     = null;
let itemCounter       = 1;

// Matching state
const matchingFiles = new Map();
let matchingInProgress = false;
let matchJobId        = null;
let matchPolling      = null;

/* ═══════════════════════════════════════════════════════════
   TAB SWITCHING
═══════════════════════════════════════════════════════════ */
function switchTab(name) {
  document.querySelectorAll('.tab-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.tab === name)
  );
  document.querySelectorAll('.tab-pane').forEach(p =>
    p.classList.toggle('active', p.id === `tab-${name}`)
  );
  if (name === 'kb') fetchKB();
}

/* ═══════════════════════════════════════════════════════════
   UPLOAD ZONE — INVOICE TAB
═══════════════════════════════════════════════════════════ */
const uploadArea  = document.getElementById('uploadArea');
const fileInput   = document.getElementById('fileInput');

uploadArea.addEventListener('dragover',  e => { e.preventDefault(); uploadArea.classList.add('dragover'); });
uploadArea.addEventListener('dragleave', ()  => uploadArea.classList.remove('dragover'));
uploadArea.addEventListener('drop', e => {
  e.preventDefault();
  uploadArea.classList.remove('dragover');
  const f = e.dataTransfer.files[0];
  if (f?.type === 'application/pdf') handleFileSelection(f);
  else showStatus('error', 'Please drop a PDF file');
});
uploadArea.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', e => { if (e.target.files[0]) handleFileSelection(e.target.files[0]); });

/* ═══════════════════════════════════════════════════════════
   INVOICE PROCESSING FLOW
═══════════════════════════════════════════════════════════ */
async function handleFileSelection(file) {
  if (file.size > 10 * 1024 * 1024) {
    showStatus('error', 'File too large (max 10 MB)');
    return;
  }

  if (pollingInterval) { clearInterval(pollingInterval); pollingInterval = null; }

  // Show PDF preview
  const url = URL.createObjectURL(file);
  document.getElementById('pdfPreview').src = url;
  document.getElementById('uploadArea').style.display = 'none';
  document.getElementById('pdfPreviewContainer').style.display = 'block';

  // Show pipeline card
  document.getElementById('pipelineCard').style.display = 'block';
  resetPipelineSteps();

  try {
    showStatus('processing', `Uploading ${file.name}…`);
    showLoading(true, 'Uploading…');

    const res  = await uploadFile(file);
    currentJobId = res.job_id;

    showStatus('processing', 'AI pipeline running…');
    showLoading(true, 'Processing invoice…');
    startPolling(currentJobId);

  } catch (err) {
    showStatus('error', `Upload error: ${err.message}`);
    showLoading(false);
  }
}

async function uploadFile(file) {
  const fd = new FormData();
  fd.append('file', file);
  const res = await apiFetch('/upload', { method: 'POST', body: fd });
  if (!res.ok) throw new Error(`Server ${res.status}`);
  return res.json();
}

function startPolling(jobId) {
  let attempts = 0;
  pollingInterval = setInterval(async () => {
    attempts++;
    if (attempts > 90) {
      clearInterval(pollingInterval);
      showStatus('error', 'Timeout — processing is taking too long');
      showLoading(false);
      return;
    }
    try {
      const status = await apiFetch(`/status/${jobId}`).then(r => r.json());

      if (status.logs) updatePipelineFromLogs(status.logs);

      if (status.status === 'COMPLETED') {
        clearInterval(pollingInterval);
        await onJobComplete(jobId);
      } else if (status.status === 'FAILED') {
        clearInterval(pollingInterval);
        showStatus('error', `Processing failed: ${status.error}`);
        showLoading(false);
      }
    } catch { /* network blip, retry */ }
  }, 2000);
}

async function onJobComplete(jobId) {
  try {
    const result = await apiFetch(`/result/${jobId}`).then(r => r.json());

    const data       = result.extracted_data || {};
    const validation = data.validation || {};
    const passed     = validation.status !== 'FAILED';

    finalizeSteps(passed);

    if (Object.keys(data).length) {
      fillFormWithExtractedData(data);
      displayAnomalyResults(data);
      showStatus('success', '✓ Invoice extracted successfully');
    } else {
      showStatus('error', 'No data could be extracted from this PDF');
    }
  } catch (err) {
    showStatus('error', `Failed to fetch result: ${err.message}`);
  } finally {
    showLoading(false);
  }
}

/* ═══════════════════════════════════════════════════════════
   PIPELINE STEP VISUALIZATION
═══════════════════════════════════════════════════════════ */
const STEP_MAP = {
  ingestion: ['ingestion', 'document ingestion', 'validated', 'pdf'],
  extraction: ['text extraction', 'chars', 'pages', 'pymupdf', 'pdfplumber'],
  cleaning: ['cleaning', 'cleaned', 'normaliz'],
  routing: ['vendor routing', 'routing'],           // removed 'profile' — fires on "Profile Building"
  ai: ['llm', 'gemini', 'fields extracted', 'extraction completed'],
  anomaly: ['anomaly detection', 'anomaly', 'error(s)', 'warning(s)'],
  learning: ['profile building', 'vendor profile', 'knowledge base'], // removed 'completed' — fires on "Extraction completed"
};

function resetPipelineSteps() {
  document.querySelectorAll('.p-step').forEach(el => {
    el.classList.remove('done', 'active', 'skipped');
  });
}

function finalizeSteps(validationPassed) {
  document.querySelectorAll('.p-step').forEach(el => {
    el.classList.remove('active');
    if (el.dataset.step === 'learning' && !validationPassed) {
      el.classList.add('skipped');
    } else {
      el.classList.add('done');
    }
  });
}

function updatePipelineFromLogs(logs) {
  const allText = logs.join(' ').toLowerCase();
  let lastDone = -1;

  const steps = Object.keys(STEP_MAP);
  steps.forEach((step, i) => {
    const matched = STEP_MAP[step].some(kw => allText.includes(kw));
    const el = document.querySelector(`.p-step[data-step="${step}"]`);
    if (!el) return;
    if (matched) {
      el.classList.add('done');
      el.classList.remove('active');
      lastDone = i;
    }
  });

  // Mark the step after the last done as active
  if (lastDone >= 0 && lastDone < steps.length - 1) {
    const next = document.querySelector(`.p-step[data-step="${steps[lastDone + 1]}"]`);
    if (next && !next.classList.contains('done')) {
      next.classList.add('active');
    }
  } else if (lastDone === -1) {
    const first = document.querySelector(`.p-step[data-step="${steps[0]}"]`);
    if (first) first.classList.add('active');
  }
}

/* ═══════════════════════════════════════════════════════════
   FILL FORM
═══════════════════════════════════════════════════════════ */
function fillFormWithExtractedData(data) {
  clearAllItems();

  fillField('gstin',            data.gstin);
  fillField('seller_gstin',     data.seller_gstin);
  fillField('seller_fssai',     data.seller_fssai);
  fillField('customer_name',    data.customer_name);
  fillField('customer_address', data.customer_address);
  fillField('place_of_supply',  data.place_of_supply);
  fillField('payment_method',   data.payment_method);
  fillField('currency',         data.currency);

  if (Array.isArray(data.items) && data.items.length > 0) {
    data.items.forEach((item, i) => {
      if (i === 0) fillItemRow(0, item);
      else { addItemRow(); fillItemRow(itemCounter - 1, item); }
    });
  }

  fillField('subtotal', data.subtotal);
  fillField('cgst',     data.cgst);
  fillField('sgst',     data.sgst);
  fillField('igst',     data.igst);
  fillField('cess',     data.cess);
  fillField('total',    data.total);
  for (const field of ['discount', 'charges', 'rounding']) fillField(field, data[field]);

  document.querySelector('.right-col')?.scrollIntoView({ behavior: 'smooth' });
}

function fillField(id, val) {
  const el = document.getElementById(id);
  if (!el) return;
  el.value = val ?? '';
  el.classList.add('auto-filled');
  setTimeout(() => el.classList.remove('auto-filled'), 2500);
}

function fillItemRow(idx, item) {
  const set = (name, val) => {
    const el = document.querySelector(`[name="${name}"]`);
    if (el && val !== null && val !== undefined) {
      el.value = val;
      el.classList.add('auto-filled');
      setTimeout(() => el.classList.remove('auto-filled'), 2500);
    }
  };
  set(`item_description_${idx}`, item.description);
  set(`item_hsn_${idx}`,         item.hsn);
  set(`item_quantity_${idx}`,     item.quantity);
  set(`item_unit_price_${idx}`,   item.unit_price);
  set(`item_tax_rate_${idx}`,     item.tax_rate);
  set(`item_discount_${idx}`,     item.discount);
  set(`item_gst_amount_${idx}`,   item.gst_amount);
  set(`item_subtotal_${idx}`,     item.subtotal);
}

/* ═══════════════════════════════════════════════════════════
   ANOMALY DETECTION PANEL
═══════════════════════════════════════════════════════════ */
function displayAnomalyResults(data) {
  const panel   = document.getElementById('anomalyPanel');
  const content = document.getElementById('anomalyContent');

  const validation = data.validation || {};
  const anomalies  = data.anomalies  || [];
  const passed     = validation.status === 'PASSED';
  const needsReview = validation.status === 'NEEDS_REVIEW';
  const statusLabel = passed ? '✓ PASSED' : needsReview ? 'Needs review' : '✗ FAILED';
  const errors     = validation.error_count   || 0;
  const warnings   = validation.warning_count || 0;

  const TYPE_ICONS = {
    MATH_MISMATCH:          '🔢',
    INVALID_GSTIN:          '🏷️',
    HSN_RATE_MISMATCH:      '💰',
    HSN_RATE_POSSIBLE_MISMATCH: '⚠️',
  };

  let html = `
    <div class="validation-summary ${passed ? 'passed' : 'failed'}">
      <span class="vs-badge ${passed ? 'passed' : 'failed'}">${statusLabel}</span>
      <span style="font-size:12px; color:var(--text-muted); margin-left:8px;">
        ${passed ? 'All checks passed' : 'Review the invoice findings below'}
      </span>
      <div class="vs-counts">
        <span class="vs-count error">${errors} error${errors !== 1 ? 's' : ''}</span>
        <span class="vs-count warning">${warnings} warning${warnings !== 1 ? 's' : ''}</span>
      </div>
    </div>
  `;

  if (anomalies.length === 0) {
    html += `<div class="anomaly-none">✓ No anomalies found — math, GSTIN format, and HSN rates all check out</div>`;
  } else {
    html += '<div class="anomaly-list">';
    anomalies.forEach(a => {
      const icon = TYPE_ICONS[a.type] || '⚠️';
      const sev  = (a.severity || 'WARNING').toLowerCase();
      html += `
        <div class="anomaly-card ${sev}">
          <div class="anomaly-icon">${icon}</div>
          <div class="anomaly-body">
            <div class="anomaly-type">${(a.type || '').replace(/_/g, ' ')}</div>
            <div class="anomaly-msg">${esc(a.message)}</div>
            ${a.confidence != null ? `<div class="anomaly-conf">Confidence: ${(a.confidence * 100).toFixed(0)}%</div>` : ''}
          </div>
          <div class="anomaly-sev ${sev}">${a.severity || 'WARNING'}</div>
        </div>`;
    });
    html += '</div>';
  }

  if (!passed) {
    html += '<p class="kb-impact kb-impact-blocked">Vendor learning requires a passing invoice validation.</p>';
  }

  content.innerHTML = html;
  panel.style.display = 'block';
}

/* ═══════════════════════════════════════════════════════════
   FORM: ITEMS & CALCULATIONS
═══════════════════════════════════════════════════════════ */
function addItemRow() {
  const tbody = document.getElementById('itemsTableBody');
  const tr    = document.createElement('tr');
  tr.className = 'item-row';
  tr.dataset.index = itemCounter;
  tr.innerHTML = `
    <td><input type="text"   name="item_description_${itemCounter}" placeholder="Description" class="ti"></td>
    <td><input type="text"   name="item_hsn_${itemCounter}" placeholder="HSN" class="ti"></td>
    <td><input type="number" name="item_quantity_${itemCounter}" placeholder="1" step="any" class="ti" onchange="calculateItemSubtotal(${itemCounter})"></td>
    <td><input type="number" name="item_unit_price_${itemCounter}" placeholder="0.00" step="any" class="ti" onchange="calculateItemSubtotal(${itemCounter})"></td>
    <td><input type="number" name="item_discount_${itemCounter}" step="0.01" class="ti" onchange="calculateItemSubtotal(${itemCounter})"></td>
    <td><input type="number" name="item_tax_rate_${itemCounter}" placeholder="18" step="any" class="ti"></td>
    <td><input type="number" name="item_gst_amount_${itemCounter}" step="0.01" class="ti"></td>
    <td><input type="number" name="item_subtotal_${itemCounter}" placeholder="0.00" step="0.01" class="ti"></td>
    <td><button type="button" class="btn-del" onclick="removeItemRow(${itemCounter})" title="Remove">×</button></td>
  `;
  tbody.appendChild(tr);
  itemCounter++;
}

function removeItemRow(idx) {
  const rows = document.querySelectorAll('.item-row');
  if (rows.length <= 1) { showStatus('warning', 'At least one item required'); return; }
  document.querySelector(`.item-row[data-index="${idx}"]`)?.remove();
  calculateTotals();
}

function calculateItemSubtotal(idx) {
  const qty   = parseFloat(document.querySelector(`[name="item_quantity_${idx}"]`)?.value)   || 0;
  const price = parseFloat(document.querySelector(`[name="item_unit_price_${idx}"]`)?.value) || 0;
  const sub   = document.querySelector(`[name="item_subtotal_${idx}"]`);
  const discount = parseFloat(document.querySelector(`[name="item_discount_${idx}"]`)?.value) || 0;
  if (sub) { sub.value = (qty * price - discount).toFixed(2); flashCalc(sub); }
  calculateTotals();
}

function calculateTotals() {
  let sub = 0;
  document.querySelectorAll('[name^="item_subtotal_"]').forEach(i => sub += parseFloat(i.value) || 0);
  const discount = parseFloat(document.getElementById('discount').value) || 0;
  const charges = parseFloat(document.getElementById('charges').value) || 0;
  const rounding = parseFloat(document.getElementById('rounding').value) || 0;
  sub += charges - discount;
  const cgst = parseFloat(document.getElementById('cgst').value) || 0;
  const sgst = parseFloat(document.getElementById('sgst').value) || 0;
  const igst = parseFloat(document.getElementById('igst').value) || 0;
  const cess = parseFloat(document.getElementById('cess').value) || 0;

  const subtotalEl = document.getElementById('subtotal');
  const totalEl    = document.getElementById('total');
  subtotalEl.value = sub.toFixed(2);
  totalEl.value    = (sub + cgst + sgst + igst + cess + rounding).toFixed(2);
  flashCalc(subtotalEl);
  flashCalc(totalEl);
}

function flashCalc(el) {
  el.style.transition = 'background 0.2s';
  el.style.background = '#dbeafe';
  setTimeout(() => { el.style.background = ''; }, 600);
}

/* ── Auto-calculate on tax field changes ────────────────── */
['cgst', 'sgst', 'igst', 'cess', 'discount', 'charges', 'rounding'].forEach(id => {
  document.getElementById(id)?.addEventListener('input', calculateTotals);
});

/* ═══════════════════════════════════════════════════════════
   FORM SUBMISSION (HITL + Excel export)
═══════════════════════════════════════════════════════════ */
document.getElementById('facturaForm').addEventListener('submit', async e => {
  e.preventDefault();
  const data = collectFormData();

  try {
    showStatus('processing', 'Generating Excel and triggering AI learning…');

    // HITL learning (fire-and-forget)
    if (currentJobId) {
      apiFetch('/learn-from-correction', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ job_id: currentJobId, corrected_data: data }),
      }).then(async res => {
        if (res.ok) {
          showHitlToast();
          setTimeout(fetchSystemMetrics, 3000);
          return;
        }
        const { detail } = await res.json();
        if (detail?.validation) displayAnomalyResults(detail);
      }).catch(console.error);
    }

    // Excel download
    const res = await apiFetch('/save-invoice-excel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });

    if (res.ok) {
      const blob = await res.blob();
      const cd   = res.headers.get('Content-Disposition') || '';
      const name = (cd.match(/filename="?(.+?)"?$/) || [])[1] || 'invoice.xlsx';
      const a    = Object.assign(document.createElement('a'), {
        href: URL.createObjectURL(blob), download: name,
      });
      document.body.appendChild(a);
      a.click();
      URL.revokeObjectURL(a.href);
      document.body.removeChild(a);
      showStatus('success', `✓ Exported: ${name}`);
    } else {
      const err = await res.json().catch(() => ({}));
      showStatus('error', `Export failed: ${err.detail || res.status}`);
    }
  } catch (err) {
    showStatus('error', `Connection error: ${err.message}`);
  }
});

function collectFormData() {
  const items = [];
  for (const row of document.querySelectorAll('.item-row')) {
    const read = field => row.querySelector(`[name="item_${field}_${row.dataset.index}"]`).value || null;
    const item = Object.fromEntries(
      ['description', 'hsn', 'quantity', 'unit_price', 'discount', 'tax_rate', 'gst_amount', 'subtotal']
        .map(field => [field, read(field)])
    );
    if (Object.values(item).some(value => value !== null)) items.push(item);
  }

  return {
    gstin:            document.getElementById('gstin').value            || null,
    seller_gstin:     document.getElementById('seller_gstin').value     || null,
    seller_fssai:     document.getElementById('seller_fssai').value     || null,
    customer_name:    document.getElementById('customer_name').value    || null,
    customer_address: document.getElementById('customer_address').value || null,
    place_of_supply:  document.getElementById('place_of_supply').value  || null,
    items,
    payment_method:   document.getElementById('payment_method').value   || null,
    currency:         document.getElementById('currency').value         || null,
    ...Object.fromEntries(
      ['subtotal', 'discount', 'charges', 'cgst', 'sgst', 'igst', 'cess', 'rounding', 'total']
        .map(field => [field, document.getElementById(field).value || null])
    ),
  };
}

/* ═══════════════════════════════════════════════════════════
   PO RECONCILIATION FLOW
═══════════════════════════════════════════════════════════ */
const matchingUploads = [
  ['po', 'po_file'],
  ['invoice', 'invoice_file'],
  ['receipt', 'receipt_file'],
];

for (const [kind, field] of matchingUploads) {
  const input = document.getElementById(`${kind}FileInput`);
  const filename = document.getElementById(`${kind}FileName`);
  const zone = document.getElementById(`${kind}UploadArea`);
  const setFile = file => {
    if (!file || !file.name.toLowerCase().endsWith('.pdf')) return;
    matchingFiles.set(field, file);
    filename.textContent = file.name;
    updateRunBtn();
  };
  input.addEventListener('change', () => setFile(input.files[0]));
  zone.addEventListener('dragover', event => {
    event.preventDefault();
    zone.classList.add('dragover');
  });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', event => {
    event.preventDefault();
    zone.classList.remove('dragover');
    setFile(event.dataTransfer.files[0]);
  });
}

function updateRunBtn() {
  document.getElementById('runMatchingBtn').disabled =
    matchingInProgress || matchingFiles.size !== matchingUploads.length;
}

function endMatching() {
  matchingInProgress = false;
  updateRunBtn();
}

async function runMatching() {
  if (matchingInProgress || matchingFiles.size !== matchingUploads.length) return;

  matchingInProgress = true;
  updateRunBtn();

  showMatchStatus('processing', 'Uploading documents…');
  showMatchLoading(true, 'Uploading documents…');
  document.getElementById('matchingResult').innerHTML = '';

  try {
    const fd = new FormData();
    for (const [field, file] of matchingFiles) fd.append(field, file);

    const res = await apiFetch('/match', { method: 'POST', body: fd });
    if (!res.ok) throw new Error(`Server ${res.status}`);

    const job = await res.json();
    matchJobId = job.job_id;

    showMatchStatus('processing', 'AI pipeline running — extracting and reconciling…');
    showMatchLoading(true, 'Extracting the three documents…');
    startMatchPolling(matchJobId);

  } catch (err) {
    showMatchStatus('error', `Failed to start: ${err.message}`);
    showMatchLoading(false);
    endMatching();
  }
}

function startMatchPolling(jobId) {
  let attempts = 0;
  matchPolling = setInterval(async () => {
    attempts++;
    if (attempts > 90) {
      clearInterval(matchPolling);
      showMatchStatus('error', 'Timeout — matching is taking too long');
      showMatchLoading(false);
      endMatching();
      return;
    }
    try {
      const status = await apiFetch(`/match-status/${jobId}`).then(r => r.json());
      if (status.status === 'COMPLETED') {
        clearInterval(matchPolling);
        const full = await apiFetch(`/match-result/${jobId}`).then(r => r.json());
        showMatchLoading(false);
        showMatchStatus('success', `✓ Matching complete — ${status.match_status?.replace(/_/g,' ')} → ${status.recommendation}`);
        renderMatchingResult(full);
        endMatching();
      } else if (status.status === 'FAILED') {
        clearInterval(matchPolling);
        showMatchStatus('error', `Matching failed: ${status.error}`);
        showMatchLoading(false);
        endMatching();
      } else {
        // Update loading text with stage hints
        const stage = status.stage || 'processing';
        const hints = {
          text_extraction: 'Extracting text from PDFs…',
          document_structuring: 'Structuring the PO, invoice, and receipt…',
          line_matching: 'Checking quantities and prices…',
        };
        showMatchLoading(true, hints[stage] || 'Processing…');
      }
    } catch { /* network blip */ }
  }, 2000);
}

/* ═══════════════════════════════════════════════════════════
   RENDER MATCHING RESULT
═══════════════════════════════════════════════════════════ */
function renderMatchingResult(data) {
  const mr = data.matching_result || {};
  const container = document.getElementById('matchingResult');

  const statusClass = {
    FULL_MATCH:    'success',
    PARTIAL_MATCH: 'warning',
    MISMATCH:      'error',
  }[mr.match_status] || 'warning';

  const recClass = {
    APPROVE:         'success',
    HOLD_FOR_REVIEW: 'warning',
    REJECT:          'error',
  }[mr.recommendation] || 'warning';

  const coverage = mr.line_coverage || {};
  const receipt = mr.receipt;
  const threeWay = mr.matching_mode === 'THREE_WAY';

  // Header fields
  const vendorStatus = mr.header?.vendor_gstin?.status || 'MISSING';
  const buyerStatus  = mr.header?.buyer_gstin?.status  || 'MISSING';
  const vcls  = vendorStatus === 'MATCH' ? 'match' : 'mismatch';
  const bcls  = buyerStatus  === 'MATCH' ? 'match' : 'mismatch';
  const poRef = mr.po_number_in_invoice;
  const prCls = poRef ? 'match' : 'mismatch';

  // Line items
  const lineRows = (mr.line_items || []).map(item => {
    const qty   = item.quantity   || {};
    const price = item.unit_price || {};
    const qCls  = (qty.status   || '').toLowerCase();
    const pCls  = (price.status || '').toLowerCase();
    const lCls  = (item.line_status || 'mismatch').toLowerCase().replace(/_/g, '-');
    const groupedQuantity = qty.total_billed_against_po_line;
    const priorBilling = qty.previously_billed_against_receipt == null ? '' : `
      <div>Previously billed on receipt ${qty.previously_billed_against_receipt}</div>
      <div>Available before invoice ${qty.remaining_receipt_before_invoice}</div>
    `;
    const aggregateLabel = groupedQuantity != null && groupedQuantity !== qty.invoice_billed
      ? `<div>Total billed against PO line ${groupedQuantity} ${esc(qty.unit)}</div>` : '';
    const varPct = price.variance_pct;
    const varTag = (varPct && Math.abs(varPct) > 0.1)
      ? `<span class="variance-tag">${varPct > 0 ? '+' : ''}${varPct.toFixed(1)}%</span>`
      : '';

    return `
      <tr>
        <td>${esc(item.po_description || '—')}</td>
        <td>${esc(item.invoice_description || '—')}</td>
        <td>
          ${qty.po_ordered ?? '—'} / ${qty.invoice_billed ?? '—'} ${esc(qty.unit)}
          <span class="badge ${qCls}">${qty.status || '—'}</span>
          ${aggregateLabel}
        </td>
        ${threeWay ? `<td>
          ${qty.accepted_quantity ?? '—'} ${esc(qty.unit)}
          ${qty.receipt_is_partial ? '<div>Partial receipt</div>' : ''}
          ${priorBilling}
          <div>${(qty.receipt_status || 'UNVERIFIED').replace(/_/g, ' ')}</div>
        </td>` : ''}
        <td>
          ${fmt(price.po_price)} / ${fmt(price.invoice_price)}
          ${varTag}
          <span class="badge ${pCls}">${price.status || '—'}</span>
        </td>
        <td><span class="ls-badge ${lCls}">${(item.line_status || '').replace(/_/g, ' ')}</span></td>
      </tr>`;
  }).join('');

  // Unmatched items
  const unmatchedPO  = mr.unmatched_po_items      || [];
  const unmatchedInv = mr.unmatched_invoice_items  || [];
  const unmatchedHtml = (unmatchedPO.length || unmatchedInv.length) ? `
    <div class="card match-section">
      <div class="card-head"><h3 class="card-title">Unmatched Items</h3></div>
      <div class="unmatched-section">
        ${unmatchedPO.length ? `
          <div class="unmatched-label">Unmatched PO Lines (${unmatchedPO.length})</div>
          ${unmatchedPO.map(i => `<div class="unmatched-item">📋 ${esc(i)}</div>`).join('')}
        ` : ''}
        ${unmatchedInv.length ? `
          <div class="unmatched-label" style="margin-top:8px;">Unverified Invoice Lines (${unmatchedInv.length})</div>
          ${unmatchedInv.map(i => `<div class="unmatched-item">🧾 ${esc(i)}</div>`).join('')}
        ` : ''}
      </div>
    </div>` : '';

  const suggestions = mr.suggested_pairs || [];
  const suggestionsHtml = suggestions.length ? `
    <div class="card match-section">
      <div class="card-head"><h3 class="card-title">Suggested Pairs for Review</h3></div>
      <div class="unmatched-section">
        ${suggestions.map(pair => `<div class="unmatched-item">
          Invoice line ${pair.invoice_index + 1} (${esc(pair.invoice_description) || '—'})
          → PO line ${pair.po_index + 1} (${esc(pair.po_description) || '—'})
        </div>`).join('')}
      </div>
    </div>` : '';

  // Flags
  const flags = mr.flags || [];
  const flagsHtml = flags.length ? `
    <div class="card match-section">
      <div class="card-head"><h3 class="card-title">Flags (${flags.length})</h3></div>
      <div class="flags-section">
        ${flags.map(f => {
          const sc2 = (f.severity || 'INFO').toLowerCase();
          return `<div class="flag-card ${sc2}">
            <span class="flag-sev ${sc2}">${f.severity}</span>
            <div class="flag-body">
              <div class="flag-code">${(f.code || '').replace(/_/g, ' ')}</div>
              <div class="flag-msg">${esc(f.message || '')}</div>
            </div>
          </div>`;
        }).join('')}
      </div>
    </div>` : '';

  // Financial summary
  const fin = mr.financial || {};
  const totalVar = fin.total_variance;
  const varCls   = Math.abs(totalVar) < 1 ? 'zero' : 'positive';

  container.innerHTML = `
    <div class="match-result-cards">

      <!-- Hero -->
      <div class="card" style="padding:24px;">
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:16px;">
          <span class="match-status-badge ${statusClass}">${(mr.match_status || '').replace(/_/g,' ')}</span>
          <span>${threeWay ? 'Three-way match' : 'PO and invoice only'}</span>
          <span>Verified line pairs ${coverage.verified ?? 0}/${coverage.invoice_lines ?? 0}</span>
          <span style="font-size:12px;color:var(--text-muted);">PO: <strong>${esc(mr.po_number||'—')}</strong></span>
          ${mr.invoice_number ? `<span>Invoice ${esc(mr.invoice_number)}</span>` : ''}
          <span class="match-recommendation ${recClass}" style="margin-left:auto;">
            ${mr.recommendation === 'APPROVE' ? '✓' : mr.recommendation === 'REJECT' ? '✗' : '⏸'}
            ${(mr.recommendation || '').replace(/_/g,' ')}
          </span>
        </div>
      </div>

      <!-- Header verification -->
      <div class="card match-section">
        <div class="card-head"><h3 class="card-title">Header Verification</h3></div>
        <div class="header-grid">
          <div class="header-field">
            <div class="hf-label">PO Reference in Invoice</div>
            <div class="hf-val ${prCls}">${poRef ? '✓ Found' : '✗ Missing'}</div>
          </div>
          ${receipt ? `<div class="header-field">
            <div class="hf-label">Goods Receipt</div>
            <div class="hf-val">${esc(receipt.receipt_number) || '—'}</div>
            <div>PO reference ${esc(receipt.po_number) || '—'} · ${esc(receipt.po_reference_status)}</div>
            <div>Receipt lines paired ${receipt.matched_lines}/${receipt.total_lines}</div>
          </div>` : ''}
          <div class="header-field">
            <div class="hf-label">Vendor GSTIN</div>
            <div class="hf-val ${vcls}">${vendorStatus}</div>
            <div style="font-size:10.5px;color:var(--text-muted);margin-top:2px;">
              PO: ${esc(mr.header?.vendor_gstin?.po) || '—'}<br>
              Inv: ${esc(mr.header?.vendor_gstin?.invoice) || '—'}
            </div>
          </div>
          <div class="header-field">
            <div class="hf-label">Buyer GSTIN</div>
            <div class="hf-val ${bcls}">${buyerStatus}</div>
            <div style="font-size:10.5px;color:var(--text-muted);margin-top:2px;">
              PO: ${esc(mr.header?.buyer_gstin?.po) || '—'}<br>
              Inv: ${esc(mr.header?.buyer_gstin?.invoice) || '—'}
            </div>
          </div>
        </div>
      </div>

      <!-- Line items -->
      <div class="card match-section">
        <div class="card-head"><h3 class="card-title">Line Item Reconciliation</h3></div>
        <div style="overflow-x:auto;">
          <table class="match-table">
            <thead>
              <tr>
                <th>PO Description</th>
                <th>Invoice Description</th>
                <th>Qty PO / Inv</th>
                ${threeWay ? '<th>Accepted Qty</th>' : ''}
                <th>Price per PO Unit</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>${lineRows || `<tr><td colspan="${threeWay ? 6 : 5}" style="text-align:center;color:var(--text-muted);padding:20px">No verified line pairs</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      ${unmatchedHtml}
      ${suggestionsHtml}
      ${flagsHtml}

      <!-- Financial summary -->
      <div class="card match-section">
        <div class="card-head"><h3 class="card-title">Financial Summary</h3></div>
        <div class="financial-grid">
          <div>
            <div class="fin-label" style="font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.4px;color:var(--text-muted);margin-bottom:6px;">Subtotal</div>
            <div class="fin-row"><span>PO</span><span class="fin-amt">${esc(fin.po_currency)} ${fmt(fin.po_subtotal)}</span></div>
            <div class="fin-row"><span>Invoice</span><span class="fin-amt">${esc(fin.invoice_currency)} ${fmt(fin.invoice_subtotal)}</span></div>
            <div class="fin-row"><span>Variance</span><span class="fin-variance ${Math.abs(fin.subtotal_variance||0)<1?'zero':'positive'}">${fmt(fin.subtotal_variance)}</span></div>
          </div>
          <div>
            <div class="fin-label" style="font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.4px;color:var(--text-muted);margin-bottom:6px;">Total</div>
            <div class="fin-row"><span>PO</span><span class="fin-amt">${esc(fin.po_currency)} ${fmt(fin.po_total)}</span></div>
            <div class="fin-row"><span>Invoice</span><span class="fin-amt">${esc(fin.invoice_currency)} ${fmt(fin.invoice_total)}</span></div>
            <div class="fin-row"><span>Variance</span><span class="fin-variance ${varCls}">${fmt(fin.total_variance)}</span></div>
          </div>
          <div>
            <div class="fin-label" style="font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.4px;color:var(--text-muted);margin-bottom:6px;">Items Count</div>
            <div class="fin-row"><span>Matched</span><span class="fin-amt">${(mr.line_items||[]).length}</span></div>
            <div class="fin-row"><span>Unmatched PO</span><span class="fin-amt">${unmatchedPO.length}</span></div>
            <div class="fin-row"><span>Unverified</span><span class="fin-amt">${unmatchedInv.length}</span></div>
          </div>
        </div>
      </div>

    </div>`;
}

/* ═══════════════════════════════════════════════════════════
   KNOWLEDGE BASE
═══════════════════════════════════════════════════════════ */
async function fetchKB() {
  const content = document.getElementById('kbContent');
  content.innerHTML = '<div class="kb-empty">Loading…</div>';

  try {
    const kb = await apiFetch('/knowledge-base').then(r => r.json());
    const entries = Object.entries(kb);
    if (entries.length === 0) {
      content.innerHTML = `
        <div class="kb-empty">
          <div style="font-size:32px;margin-bottom:10px;">🧠</div>
          <p>No vendors in the knowledge base yet.</p>
          <p style="margin-top:6px;">Upload an invoice, correct any extraction errors, then export — the AI will learn rules for that vendor.</p>
        </div>`;
      return;
    }
    let rows = entries.map(([gstin, data]) => `
      <tr>
        <td><span class="kb-gstin">${esc(gstin)}</span></td>
        <td>
          ${data.rules
            ? `<div class="kb-rules">${esc(data.rules)}</div>`
            : `<span class="kb-no-rules">No specific rules yet</span>`}
        </td>
        <td style="white-space:nowrap;color:var(--text-muted);font-size:11px;">${data.updated_at || '—'}</td>
      </tr>`).join('');
    content.innerHTML = `
      <table class="kb-table">
        <thead>
          <tr>
            <th style="width:200px;">GSTIN</th>
            <th>Learned Rules</th>
            <th style="width:140px;">Last Updated</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>`;
  } catch {
    content.innerHTML = '<div class="kb-empty" style="color:var(--red);">Failed to load knowledge base</div>';
  }
}

/* ═══════════════════════════════════════════════════════════
   SYSTEM METRICS
═══════════════════════════════════════════════════════════ */
async function fetchSystemMetrics() {
  try {
    const d = await apiFetch('/system-metrics').then(r => r.json());
    document.getElementById('statVendors').textContent = d.vendors_mastered;
    document.getElementById('statTokens').textContent  = d.tokens_saved?.toLocaleString() || '—';
    document.getElementById('statTime').textContent    = d.avg_auto_time || '—';
  } catch { /* silently fail */ }
}

/* ═══════════════════════════════════════════════════════════
   UI HELPERS
═══════════════════════════════════════════════════════════ */
function showStatus(type, msg) {
  const el = document.getElementById('statusIndicator');
  el.className    = `status-banner ${type}`;
  el.textContent  = msg;
  el.style.display = 'block';
  clearTimeout(statusTimeout);
  if (type === 'success' || type === 'warning') {
    statusTimeout = setTimeout(() => { el.style.display = 'none'; }, 5000);
  } else if (type === 'error') {
    statusTimeout = setTimeout(() => { el.style.display = 'none'; }, 15000);
  }
}

function showLoading(show, text) {
  const wrap = document.getElementById('loadingWrap');
  wrap.style.display = show ? 'flex' : 'none';
  if (text) document.getElementById('loadingText').textContent = text;
}

function showMatchStatus(type, msg) {
  const el = document.getElementById('matchStatusBanner');
  el.className    = `status-banner ${type}`;
  el.textContent  = msg;
  el.style.display = 'block';
}

function showMatchLoading(show, text) {
  const wrap = document.getElementById('matchLoadingWrap');
  wrap.style.display = show ? 'flex' : 'none';
  if (text) document.getElementById('matchLoadingText').textContent = text;
}

function resetUploadArea() {
  document.getElementById('uploadArea').style.display = '';
  document.getElementById('pdfPreviewContainer').style.display = 'none';
  document.getElementById('pdfPreview').src = '';
  document.getElementById('fileInput').value = '';
  document.getElementById('statusIndicator').style.display = 'none';
  document.getElementById('pipelineCard').style.display = 'none';
  resetPipelineSteps();
}

function clearForm() {
  currentJobId = null;
  document.getElementById('facturaForm').reset();
  clearAllItems();
  ['subtotal','cgst','sgst','igst','cess','total'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('anomalyPanel').style.display = 'none';
  resetUploadArea();
  showStatus('success', 'Form cleared');
}

function clearAllItems() {
  document.getElementById('itemsTableBody').replaceChildren();
  itemCounter = 0;
  addItemRow();
}

function showHitlToast() {
  const t = document.getElementById('hitlToast');
  t.style.display = 'block';
  setTimeout(() => { t.style.display = 'none'; }, 6000);
}

/* Utility: escape HTML */
function esc(str) {
  return String(str || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
/* Utility: format number */
function fmt(n) {
  if (n === null || n === undefined) return '—';
  return parseFloat(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/* ═══════════════════════════════════════════════════════════
   INIT
═══════════════════════════════════════════════════════════ */
function loadDashboard() {
  fetchSystemMetrics();
  fetchKB();
}

document.addEventListener('DOMContentLoaded', async () => {
  if (!API) {
    loadDashboard();
    return;
  }

  const health = await apiFetch('/health', { credentials: 'omit' }).catch(() => null);
  if (health?.status !== 401) {
    loadDashboard();
    return;
  }

  const dialog = document.getElementById('operatorLogin');
  const form = document.getElementById('operatorLoginForm');
  const password = document.getElementById('operatorPassword');
  const status = document.getElementById('operatorLoginStatus');
  const submit = form.querySelector('button');

  dialog.addEventListener('cancel', event => event.preventDefault());
  form.addEventListener('submit', async event => {
    event.preventDefault();
    submit.disabled = true;
    status.textContent = 'Connecting to AuditIQ…';

    try {
      const credentials = new TextEncoder().encode(`auditiq:${password.value}`);
      const token = btoa(Array.from(credentials, byte => String.fromCharCode(byte)).join(''));
      const authorization = `Basic ${token}`;
      const response = await apiFetch('/health', { headers: { Authorization: authorization } });
      if (response.status === 401) {
        status.textContent = 'Incorrect access password.';
        return;
      }
      if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('Backend unavailable');
      }

      operatorAuthorization = authorization;
      password.value = '';
      dialog.close();
      loadDashboard();
    } catch {
      status.textContent = 'AuditIQ is unavailable. If the backend is waking up, try again in a minute.';
    } finally {
      submit.disabled = false;
    }
  });

  dialog.showModal();
});

window.addEventListener('beforeunload', () => {
  clearInterval(pollingInterval);
  clearInterval(matchPolling);
});
