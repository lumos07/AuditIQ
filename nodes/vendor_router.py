import re
import logging
from models.state import PipelineState
from utils.vendor_kb import get_vendor_rules

def vendor_router_node(state: PipelineState) -> PipelineState:
    """
    Scans the extracted raw text for a GSTIN. If found, retrieves any saved vendor rules
    from the Knowledge Base and attaches them to the state.
    """
    logger = logging.getLogger("VendorRouter")
    logger.info("Routing based on vendor...")
    
    state = state.update_stage("Vendor Routing")
    
    text = state.text_content.raw_text or ""
    
    # Regex for Indian GSTIN (e.g., 29GGGGG1314R9Z6)
    # 2 digits, 5 uppercase letters, 4 digits, 1 uppercase letter, 1 alphanumeric, 'Z', 1 alphanumeric
    gstin_pattern = r'\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z0-9]{1}Z[A-Z0-9]{1}\b'
    
    # Let's search the first 3000 characters to find the seller GSTIN
    # E-commerce PDFs often have multiple, we just take the first one or we can take the most frequent.
    # For MVP, we take the first valid GSTIN we find.
    matches = re.findall(gstin_pattern, text[:5000].upper())
    
    if matches:
        # Assuming the first GSTIN found is the primary seller
        seller_gstin = matches[0]
        logger.info(f"Found GSTIN: {seller_gstin}")
        
        rules = get_vendor_rules(seller_gstin)
        if rules:
            logger.info(f"Known vendor detected. Injecting {len(rules)} chars of rules.")
            state.vendor_rules = rules
            state.is_new_vendor = False
            state = state.add_message(f"Rules applied for known vendor: {seller_gstin}")
        else:
            logger.info("New vendor detected. No rules found.")
            state.vendor_rules = ""
            state.is_new_vendor = True
            # Temporarily save the detected GSTIN for the profile builder
            state.logging.debug_info['detected_seller_gstin'] = seller_gstin
            state = state.add_message("New vendor detected. Rules will be created upon completion.")
    else:
        logger.warning("No GSTIN found in text. Treating as new vendor.")
        state.vendor_rules = ""
        state.is_new_vendor = True

    return state
