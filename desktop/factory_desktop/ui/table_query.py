"""Presentation-only search in engineering tables.

Siemens IEC ``Q`` and German ``A`` designate the output area; the
alternative spelling is used for search only, never to rewrite RAW data.
"""
from __future__ import annotations

import re

# Match output addresses rather than arbitrary words containing Q or A.
# Also accept Cyrillic А, which is visually identical to Latin A.
_OUTPUT_ADDRESS = re.compile(
    r'(?<![\w])%?\s*([QAА])\s*(\d+)(\s*\.\s*\d+)?(?![\w])',
    re.IGNORECASE,
)


def _normalize_output_address(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        bit = re.sub(r'\s+', '', match.group(3) or '')
        return f'@OUTPUT:{match.group(2)}{bit}'

    return _OUTPUT_ADDRESS.sub(replace, value.casefold())


def row_matches_query(values, query: str) -> bool:
    """Match *any* exported column, with optional Q/A output aliases.

    The original cell values are not altered. Searches are substring-based,
    case-insensitive, and don't depend on the current displayed page.
    """
    needle = str(query).strip().casefold()
    if not needle:
        return True
    normalized = _normalize_output_address(needle)
    alias_requested = normalized != needle
    for value in values:
        cell = str(value).casefold()
        if needle in cell or alias_requested and normalized in _normalize_output_address(cell):
            return True
    return False
