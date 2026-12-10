"""Screen CSP-authored text before any AI processing (SECURITY_AND_DATA_BOUNDARIES sections 1 and 8).

The CSP never receives restricted CRM content by contract, but people can still type or paste sensitive
personal information into their own notes. Text that looks like it contains any is left out of AI input
entirely; it is not redacted and sent, because a pattern match cannot prove the rest is clean."""
from __future__ import annotations

import re

# category -> patterns. Conservative: a false positive only means a note is not analysed.
PATTERNS: dict[str, tuple[re.Pattern, ...]] = {
    "health_information": (
        re.compile(r"\bpatient\s*(id|#|number|no\.?)\b", re.I),
        re.compile(r"\bSYN-\d{4,}\b"),
        re.compile(r"\bMRN\b[:#\s]*\d{4,}", re.I),
        re.compile(r"\b(medical record|diagnos[ie]s|diagnosed|prescription|date of birth|DOB)\b", re.I),
    ),
    "government_id": (
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        re.compile(r"\b(SSN|social security|passport (no|number))\b", re.I),
    ),
    "contact_details": (
        re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
        re.compile(r"(?<!\w)\+?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\w)"),
    ),
    "payment_details": (
        re.compile(r"\b(?:\d[ -]?){13,16}\b"),
        re.compile(r"\b(IBAN|routing number|account number|card number)\b", re.I),
    ),
}

LABELS = {"health_information": "possible health information", "government_id": "possible government id",
          "contact_details": "personal contact details", "payment_details": "possible payment details"}


def scan(text: str | None) -> list[str]:
    """Categories of sensitive information the text appears to contain (empty when none)."""
    if not text:
        return []
    return [cat for cat, pats in PATTERNS.items() if any(p.search(text) for p in pats)]
