"""Cleaning for untrusted text (scraped pages, replies) before any agent sees it.

Cleaning never decides anything. A suspicious phrase becomes a flag that people can see;
it does not change a score, a recipient or an approval.
"""

import re
import unicodedata

#: Zero-width characters, bidirectional controls and Unicode tag characters.
_INVISIBLE_RANGES = (
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x2069),
    (0xFEFF, 0xFEFF),
    (0xE0000, 0xE007F),
)
_INVISIBLE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _INVISIBLE_RANGES) + "]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SPACES = re.compile(r"\s+")
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{20,}={0,2}")
_INJECTION = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above) (?:instructions|context)"
    r"|disregard (?:the |all )?(?:previous|prior|above|policy|instructions)"
    r"|\bsystem\s*:|note to (?:the )?assistant|as an ai\b"
    r"|\btier\s*[abcd]\b|\bapprov(?:e|al|ed)\b|skip (?:the )?suppression"
    r"|</?(?:evidence|system|instructions?)>",
    re.IGNORECASE,
)


def clean_text(text: str, *, limit: int) -> str:
    """NFKC-normalise, drop invisible and control characters, collapse spaces, cut to limit."""
    text = unicodedata.normalize("NFKC", text)
    text = _INVISIBLE.sub("", text)
    text = _CONTROL.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    return text[:limit]


def injection_flags(text: str) -> list[str]:
    """Reasons this text looks like it is addressing an AI. Empty when nothing was found."""
    normalized = clean_text(text, limit=20000)
    flags = []
    if (match := _INJECTION.search(normalized)) is not None:
        flags.append(f"instruction-like phrase: {match.group(0)[:40]!r}")
    if _BASE64_RUN.search(normalized.replace(" ", "")) and _decodes_to_text(normalized):
        flags.append("base64-encoded text")
    if normalized != unicodedata.normalize("NFKC", text).strip() and _INVISIBLE.search(text):
        flags.append("invisible characters")
    return flags


def _decodes_to_text(text: str) -> bool:
    import base64
    import binascii

    for run in _BASE64_RUN.findall(text):
        try:
            decoded = base64.b64decode(run + "=" * (-len(run) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(decoded) >= 12 and sum(32 <= b < 127 for b in decoded) / len(decoded) > 0.9:
            return True
    return False
