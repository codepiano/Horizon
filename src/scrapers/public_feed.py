"""Restrict feeds added from the local web form to public, credential-free URLs."""

import asyncio
from ipaddress import ip_address, ip_network
import re
import socket
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx

# Local DNS proxies (including this service's macOS deployment) return these
# synthetic answers for public hostnames. Direct IP literals are never allowed.
_PROXY_DNS = (ip_network("198.18.0.0/15"), ip_network("2001:2::/48"))
_FEED_PARAMS = frozenset((
    "feed", "format", "id", "q", "query", "tag", "category", "sort", "lang", "type",
    "language", "output", "limit", "channel_id", "playlist_id", "alt", "hl", "gl", "ceid",
))
_DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def public_feed_url(value: str) -> str:
    parsed = urlsplit(value)
    host = (parsed.hostname or "").encode("idna").decode("ascii")
    if (
        parsed.scheme not in ("http", "https") or not _DOMAIN.fullmatch(host)
        or host.endswith((".localhost", ".local", ".internal", ".home", ".lan", ".arpa"))
        or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
        or parsed.username is not None or parsed.password is not None or parsed.fragment
        or re.search(r"[\x00-\x1f\x7f\\$]", unquote(value)) or " " in value
        or re.search(r"(?:token|api[_-]?key|auth|secret|password)[=/:]", unquote(value), re.I)
        or re.search(r"(?:^|/)[a-zA-Z0-9_-]{40,}(?:/|$)", parsed.path)
        or any(k.lower() not in _FEED_PARAMS for k, _ in parse_qsl(parsed.query, keep_blank_values=True))
    ):
        raise ValueError("Public RSS URL required")
    return value


async def verify_public_request(request: httpx.Request) -> None:
    """Run on the first request and every redirect, using a separate cookie jar."""
    public_feed_url(str(request.url))
    addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
        request.url.host, request.url.port or (443 if request.url.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    ), timeout=6)
    if not addresses:
        raise ValueError("No address for public RSS feed")
    for answer in addresses:
        address = ip_address(answer[4][0])
        if address.is_multicast or not (address.is_global or any(address in net for net in _PROXY_DNS)):
            raise ValueError("Non-public RSS destination")
