"""IP allowlist for the access token (HELMREVIEW_API_ALLOWED_IPS).

A comma-separated list of addresses and networks, e.g. `192.168.1.10, 10.0.0.0/8, fd00::/8`. Empty (the default)
means the access token works from anywhere. When it is set, a request that authenticates with the token (the
`Authorization: Bearer` header, the token cookie or the token login) is refused unless it comes from a listed
network. A single sign-on session is not checked: the provider is the control for people, the list is for the
token that scripts and CI hold.

Behind a reverse proxy set HELMREVIEW_TRUST_PROXY=1: the client address is then the last entry of X-Forwarded-For,
the one the proxy itself added (earlier entries come from the client and can be forged). Only set it when every
request really passes through such a proxy.
"""
from __future__ import annotations

import ipaddress
import logging
import os

log = logging.getLogger("helmreview")
ENV = "HELMREVIEW_API_ALLOWED_IPS"
ENV_PROXY = "HELMREVIEW_TRUST_PROXY"


def parse_networks(raw: str):
    """The networks in `raw`. An entry that is not an address or network is logged and skipped (never widened), so
    a typo cannot open the token up."""
    nets = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("%s: ignoring %r (not an IP address or network)", ENV, part)
    return nets


def enabled() -> bool:
    return bool(os.environ.get(ENV, "").strip())


def client_ip(peer: str, headers) -> str:
    """The client address: the socket peer, or with HELMREVIEW_TRUST_PROXY the last X-Forwarded-For entry."""
    if os.environ.get(ENV_PROXY, "").strip().lower() in ("1", "true", "yes", "on"):
        last = (headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        if last:
            return last
    return peer or ""


def ip_allowed(ip: str) -> bool:
    """True when no allowlist is set, or `ip` lies in one of its networks (a list of only bad entries lets nobody in)."""
    if not enabled():
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr.version == n.version and addr in n for n in parse_networks(os.environ.get(ENV, "")))
