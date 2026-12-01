"""Checks that an email domain can receive mail (it publishes MX records).

Uses DNS-over-HTTPS (Cloudflare), so no extra package is needed. Only the domain is sent,
never the full address. This confirms the domain accepts mail; it does not prove a
particular mailbox exists, and no message or probe is sent to it.
"""

from dataclasses import dataclass

import httpx

from spyne_gtm.core.http import tls

DOH_URL = "https://cloudflare-dns.com/dns-query"


@dataclass(frozen=True)
class MailCheck:
    domain: str
    accepts_mail: bool
    mx: list[str]
    detail: str


async def check_domain(domain: str, *, client: httpx.AsyncClient | None = None) -> MailCheck:
    own = client is None
    http = client or httpx.AsyncClient(timeout=15, verify=tls())
    try:
        response = await http.get(
            DOH_URL,
            params={"name": domain, "type": "MX"},
            headers={"accept": "application/dns-json"},
        )
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return MailCheck(domain, False, [], f"lookup failed: {type(exc).__name__}")
    finally:
        if own:
            await http.aclose()
    if data.get("Status") != 0:
        return MailCheck(domain, False, [], "domain not found")
    hosts = sorted(
        {
            str(a.get("data", "")).split()[-1].rstrip(".")
            for a in data.get("Answer", [])
            if a.get("type") == 15
        }
    )
    hosts = [h for h in hosts if h and h != "."]  # "0 ." is a null MX: mail refused
    if not hosts:
        return MailCheck(domain, False, [], "no mail servers (MX) published")
    return MailCheck(domain, True, hosts, "accepts mail")
