"""
HSN-to-GST rate validator.

Loads the CBIC rate table once (lazy, module-level cache) and validates
whether a billed GST rate is correct for a given HSN code.

Lookup is hierarchical: tries 8-digit → 6-digit → 4-digit → 2-digit (chapter level),
so an invoice line with HSN 84713010 will fall back to 8471 if the 8-digit code
is not in the table.
"""

import json
import re
import os
import logging
from typing import Optional

logger = logging.getLogger(__name__)

_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "hsn_rates.json")
_RATES: Optional[dict] = None


def _load() -> dict:
    global _RATES
    if _RATES is None:
        try:
            with open(_DB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Strip the _meta key so only HSN codes remain
            _RATES = {k: v for k, v in data.items() if not k.startswith("_")}
            logger.debug(f"HSN rate table loaded: {len(_RATES)} entries")
        except Exception as exc:
            logger.error(f"Failed to load HSN rates from {_DB_PATH}: {exc}")
            _RATES = {}
    return _RATES


def lookup_hsn(hsn_code: str) -> Optional[dict]:
    """
    Return the rate-table entry for hsn_code, or None if not found.

    Tries lengths [8, 6, 4, 2] in order so that a specific code falls back
    to its chapter-level entry when no exact match exists.
    """
    rates = _load()
    # Normalise: remove spaces and non-digit/non-alpha chars
    hsn = re.sub(r"[^0-9A-Za-z]", "", str(hsn_code)).strip()
    if not hsn:
        return None

    for length in (8, 6, 4, 2):
        key = hsn[:length]
        if key in rates:
            return {**rates[key], "matched_code": key}
    return None


def validate_item_rate(hsn_code: str, billed_rate: float) -> dict:
    """
    Validate the billed GST rate against the expected rate for hsn_code.

    Returns a dict with:
        status          : MATCH | MISMATCH | POSSIBLE_MISMATCH | HSN_NOT_FOUND
        expected_rate   : float or None
        billed_rate     : float
        description     : str or None
        flag            : human-readable explanation (None on clean MATCH)
        confidence      : 0.0–1.0
    """
    result: dict = {
        "hsn": hsn_code,
        "billed_rate": billed_rate,
        "status": "HSN_NOT_FOUND",
        "expected_rate": None,
        "description": None,
        "flag": None,
        "confidence": 0.0,
    }

    entry = lookup_hsn(hsn_code)
    if entry is None:
        result["flag"] = (
            f"HSN {hsn_code} not found in rate table — verify manually against CBIC notifications"
        )
        return result

    expected = entry["rate"]
    result["expected_rate"] = expected
    result["description"] = entry["description"]

    # Allow up to 0.5 % rounding tolerance
    within_tolerance = abs(billed_rate - expected) <= 0.5

    if entry.get("conditional"):
        note = entry.get("note", f"Rate depends on context; typically {expected}%")
        if within_tolerance:
            result["status"] = "MATCH"
            result["confidence"] = 0.75  # lower because the condition wasn't verified
        else:
            result["status"] = "POSSIBLE_MISMATCH"
            result["flag"] = (
                f"HSN {hsn_code} ({entry['description']}): billed at {billed_rate}% "
                f"but rate is context-dependent. Note: {note}"
            )
            result["confidence"] = 0.65
    else:
        if within_tolerance:
            result["status"] = "MATCH"
            result["confidence"] = 1.0
        else:
            result["status"] = "MISMATCH"
            result["flag"] = (
                f"HSN {hsn_code} ({entry['description']}) should attract {expected}% GST "
                f"but invoice charges {billed_rate}%"
            )
            result["confidence"] = 0.95

    return result
