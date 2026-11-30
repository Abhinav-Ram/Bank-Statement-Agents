"""Mask identifiers before text leaves the machine for a cloud LLM.

Digit runs of 8+ (account, card, phone, UPI/NEFT reference numbers) keep their last 4 digits:
'50100234567890' → 'XXXXXXXXXX7890'. Card numbers printed in groups ('4111 1111 1111 1234') too.
Amounts are left alone: they carry separators ('1,23,456.78') or decimals, and the row-repair
guardrail depends on them. Names in narrations are NOT masked (no reliable way to find them);
real statements should be processed with the cloud LLM off.
"""

import re

_CARD = re.compile(r"\b\d{4}([ -])\d{4}\1\d{4}\1\d{4}\b")
_LONG = re.compile(r"(?<![\d.,])\d{8,}(?![\d]|[.,]\d)")


def _keep4(m: re.Match) -> str:
    s = m.group(0)
    digits = [c for c in s if c.isdigit()]
    keep = len(digits) - 4
    out, seen = [], 0
    for c in s:
        if c.isdigit():
            out.append("X" if seen < keep else c)
            seen += 1
        else:
            out.append(c)
    return "".join(out)


def mask_numbers(text: str) -> str:
    return _LONG.sub(_keep4, _CARD.sub(_keep4, text))
