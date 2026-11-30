"""URL and domain normalization used by models, compliance and the cache."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PARAMS = frozenset({"gclid", "fbclid", "msclkid", "mc_cid", "mc_eid"})
_DEFAULT_PORTS = {"http": 80, "https": 443}
_LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)")
_PRIVATE_SUFFIXES = ("local", "localhost", "internal", "lan", "home.arpa")


def _clean_host(host: str) -> str:
    host = host.strip().rstrip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError(f"invalid host name: {host!r}") from exc


def normalize_domain(value: str) -> str:
    """Return the bare host of a domain or URL, without ``www.``, port or credentials.

    IP addresses and local-network names are rejected. This does not resolve DNS,
    so fetchers must still check the address they connect to.
    """
    text = value.strip()
    if not text:
        raise ValueError("domain is empty")
    parts = urlsplit(text if "//" in text else f"//{text}")
    host = _clean_host(parts.hostname or "")
    host = host.removeprefix("www.")
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
        raise ValueError(f"not a domain: {value!r}")
    # A public top-level domain starts with a letter; numeric endings are IP forms.
    private = any(domain_matches(host, suffix) for suffix in _PRIVATE_SUFFIXES)
    if private or not labels[-1][0].isalpha():
        raise ValueError(f"not a public domain: {value!r}")
    return host


def domain_matches(host: str, domain: str) -> bool:
    """True when ``host`` is ``domain`` or one of its subdomains."""
    return host == domain or host.endswith(f".{domain}")


def normalize_url(url: str) -> str:
    """Canonical form of an http(s) URL for cache keys and de-duplication.

    Tracking parameters and ordinary fragments are dropped. Fragments that act
    as client-side routes (``#/`` and ``#!``) are kept.
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        raise ValueError(f"not an http(s) URL: {url!r}")
    host = _clean_host(parts.hostname)
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    port = parts.port
    netloc = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
        )
    )
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    return urlunsplit((scheme, netloc, parts.path or "/", query, fragment))
