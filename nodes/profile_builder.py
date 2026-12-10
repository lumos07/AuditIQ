import logging
import json
from models.state import PipelineState
from utils.gemini import generate
from utils.vendor_kb import save_vendor_rules

PROFILE_BUILDER_PROMPT = """You are an expert AI Invoice Analyst.
We just successfully extracted the following JSON data from a new vendor's invoice.
Here is the extracted JSON:
{extracted_json}

Here is the raw text of the invoice:
---
{raw_text}
---

Your task is to write 2 or 3 extremely concise, actionable rules describing how this specific vendor formats their invoices. 
Focus on:
1. What label do they use for the total?
2. Do they have multiple sub-invoices or hidden fees?
3. Any unique quirks about their layout?

Output ONLY the rules as plain text. Do not include any JSON or markdown blocks.
"""

def generate_and_save_profile(detected_gstin: str, extracted_json: dict, raw_text: str):
    """
    Calls the LLM to generate rules based on the JSON and text, and saves them.
    """
    logger = logging.getLogger("ProfileBuilder")
    try:
        user_prompt = PROFILE_BUILDER_PROMPT.replace(
            "{extracted_json}", json.dumps(extracted_json, indent=2)
        ).replace(
            "{raw_text}", raw_text or ""
        )

        rules = generate(user_prompt).text
        logger.info(f"Generated Rules:\n{rules}")
        
        # Save to KB
        save_vendor_rules(detected_gstin, rules)
        return rules
    except Exception as e:
        logger.error(f"Error generating profile: {e}")
        raise e

def profile_builder_node(state: PipelineState) -> PipelineState:
    """
    If the invoice is from a new vendor, this agent analyzes the successful extraction 
    and generates rules for future use.
    """
    logger = logging.getLogger("ProfileBuilder")
    
    if not state.is_new_vendor:
        logger.info("Vendor is already known. Skipping profile builder.")
        return state
        
    if not state.extracted_data or state.status == "FAILED":
        logger.info("Extraction failed or no data. Skipping profile builder.")
        return state

    validation = state.extracted_data.get("validation", {})
    if validation.get("status") != "PASSED":
        logger.info("Anomaly detection found errors — skipping KB update to protect data integrity.")
        state = state.add_message("Knowledge base skipped: invoice validation must pass first")
        return state

    detected_gstin = state.logging.debug_info.get('detected_seller_gstin')
    if not detected_gstin:
        logger.warning("No GSTIN detected in the text, cannot save vendor profile.")
        return state

    logger.info(f"Generating new vendor profile for GSTIN: {detected_gstin}")
    state = state.update_stage("Profile Building")
    
    try:
        generate_and_save_profile(
            detected_gstin=detected_gstin,
            extracted_json=state.extracted_data,
            raw_text=state.text_content.raw_text or ""
        )
        state = state.add_message(f"Vendor profile saved successfully for {detected_gstin}")
    except Exception as e:
        state.add_warning(f"Failed to generate vendor profile: {str(e)}")

    return state
