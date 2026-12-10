from models.state import PipelineState

# ================================
# MAIN PROMPT - FULL EXTRACTION
# ================================

EXTRACTION_SYSTEM_PROMPT = """You are an expert accountant specializing in extracting data from Indian invoices.
Your task is to analyze the invoice text and extract specific data in a valid JSON format.
Respond ONLY with JSON, without markdown blocks, without any additional explanations."""

EXTRACTION_USER_PROMPT = """Analyze the following Indian invoice text and extract the data in JSON format.

STRICT RULES:
1. Extract ONLY information explicitly present in the text.
2. DO NOT invent, infer, or reformat data (except numbers).
3. If a field does not exist: use null.
4. If there is ambiguity: use the most specific and exact value.
5. All amounts must have up to 2 decimals (e.g., 1500.00).
6. DO NOT include any markdown code blocks (like ```json), just output raw JSON text.
7. IMPORTANT: If the document contains MULTIPLE invoices or sub-invoices (e.g. main product, warranty, shipping, fees), you MUST aggregate ALL items from ALL invoices into the 'items' array. The 'total', 'subtotal', 'cgst', 'sgst', 'igst', and 'cess' MUST be the combined grand total of all invoices. Use the Seller details from the primary invoice (usually the one with the highest value).

JSON STRUCTURE TO RETURN:

- gstin: GSTIN of the CUSTOMER (Bill To). String or null.
- invoice_number: Exact invoice number as printed, preserving punctuation and leading zeros. Use null if missing or if multiple invoices have different numbers.
- po_number: Explicit purchase order reference, or null.
- seller_gstin: GSTIN of the SELLER. String or null.
- seller_fssai: FSSAI License No of the SELLER. String or null.
- customer_name: EXACT Name or Company Name of the customer (Bill To). String or null.
- customer_address: Complete address of the customer (Bill To). String or null.
- place_of_supply: Place of Supply (usually State Name). String or null.
- items: Array of objects with each product or service. Each object must have:
  - description: String
  - sku: Explicit product code, or null.
  - unit: Explicit unit of measure for the quantity and unit price, or null.
  - hsn: String (HSN code)
  - quantity: Number
  - unit_price: Number (Product Rate)
  - discount: Number or null (explicit line discount before tax)
  - subtotal: Number (stated taxable amount for the item after any line discount)
  - gst_amount: Number or null (explicit combined GST amount for this item, excluding cess)
  - tax_rate: Number (Total GST % for this line item, e.g. 18.0 for 18% GST. Null if not stated.)
- payment_method: Payment condition/method. String or null.
- currency: ISO Code (INR for Indian Rupees). String or null.
- subtotal: Stated subtotal before taxes, after invoice-level adjustments. Number or null.
- discount: Explicit invoice-level discount before tax, excluding line discounts. Number or null.
- charges: Explicit invoice-level taxable charges excluded from line items. Number or null.
- rounding: Explicit signed adjustment to the grand total. Number or null.
- cgst: Total CGST Amount. Number or null.
- sgst: Total SGST or UTGST Amount. Number or null.
- igst: Total IGST Amount. Number or null.
- cess: Total Cess Amount. Number or null.
- total: Total Invoice Value to pay. Number or null.

EXAMPLE FORMAT:
{
  "gstin": "09AAKCC1645G1ZN",
  "seller_gstin": "07AAKCC1645G1ZN",
  "seller_fssai": "12822999000310",
  "customer_name": "SAURAV",
  "customer_address": "715,BH-3, BH3, IIIT-ALLAHABAD...",
  "place_of_supply": "UTTAR PRADESH",
  "items": [
    {
      "description": "CONSULTING SERVICE",
      "hsn": "998311",
      "quantity": 1.00,
      "unit_price": 1500.00,
      "subtotal": 1500.00,
      "tax_rate": 18.0
    }
  ],
  "payment_method": "CREDIT",
  "currency": "INR",
  "subtotal": 1500.00,
  "cgst": 135.00,
  "sgst": 135.00,
  "igst": null,
  "cess": 0.00,
  "total": 1770.00
}

INVOICE TEXT:
---
{cleaned_text}
---

Respond exclusively with the JSON:
"""

# ================================
# PROMPT GENERATOR FUNCTION
# ================================
def generate_extraction_prompts(text, vendor_rules="") -> tuple[str,str]:
    """
    Generates extraction prompts using the current state.
    
    Args:
        text: Cleaned text
        vendor_rules: Vendor specific rules
        
    Returns:
        tuple: (system_prompt, user_prompt)
    """
    system_prompt = EXTRACTION_SYSTEM_PROMPT
    
    # Verify that text is available
    if not text:
        raise ValueError("No cleaned text available in state")
    
    user_prompt = EXTRACTION_USER_PROMPT.replace(
        "{cleaned_text}", text
    )

    if vendor_rules:
        rules_section = f"\n=== VENDOR SPECIFIC RULES ===\n{vendor_rules}\n===========================\n"
        user_prompt = rules_section + user_prompt

    return system_prompt, user_prompt