import json
import os
import logging

logger = logging.getLogger("VendorKB")
KB_FILE = os.getenv(
    "VENDOR_KB_PATH",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "vendor_profiles.json"),
)

def load_kb():
    if not os.path.exists(KB_FILE):
        os.makedirs(os.path.dirname(KB_FILE), exist_ok=True)
        return {}
    try:
        with open(KB_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading Vendor KB: {e}")
        return {}

def save_kb(data):
    try:
        os.makedirs(os.path.dirname(KB_FILE), exist_ok=True)
        with open(KB_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Error saving Vendor KB: {e}")

def get_vendor_rules(gstin: str) -> str:
    """Returns custom rules for a given GSTIN, or empty string if not found."""
    kb = load_kb()
    return kb.get(gstin, {}).get("rules", "")

def save_vendor_rules(gstin: str, rules: str):
    """Saves custom rules for a given GSTIN."""
    kb = load_kb()
    if gstin not in kb:
        kb[gstin] = {}
    kb[gstin]["rules"] = rules
    save_kb(kb)
