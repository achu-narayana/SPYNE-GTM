"""Demo-mode rule: only reserved test domains may leave this program.

Reserved by RFC 2606 and RFC 6761, so no real business can own them. This is a constant in
code, not configuration, so that a settings change cannot point the demo at real dealers.
"""

from spyne_gtm.core.urls import normalize_domain

RESERVED_SUFFIXES = (".test", ".example", ".invalid")
RESERVED_DOMAINS = frozenset({"example.com", "example.net", "example.org"})


def is_reserved_domain(domain: str) -> bool:
    """True for a reserved test domain. Malformed or local names are not test domains."""
    try:
        host = normalize_domain(domain)
    except ValueError:
        return False
    if host.endswith(RESERVED_SUFFIXES):
        return True
    return any(host == d or host.endswith(f".{d}") for d in RESERVED_DOMAINS)
