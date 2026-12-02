"""Company enrichment: fetch the sender's homepage so the scorer can check fit.

Two providers share one interface. ``FixtureProvider`` reads hand-written
pages from ``evals/leads/companies`` so evals and tests are deterministic and
offline. ``WebProvider`` fetches the live homepage, and because the domain
comes from an untrusted form post it is built as an SSRF boundary:

* https only, port 443, no credentials in the URL, no IP literals;
* every DNS answer must be a public address (private, loopback, link-local,
  CGNAT, reserved and multicast are refused) and the connection is pinned to
  the vetted address, so a DNS rebind between check and connect cannot
  redirect it inside the network;
* redirects are followed by hand, only within the same site, re-checked hop
  by hop;
* a short timeout and a cap on decoded bytes (which also bounds gzip bombs).
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from tradeline.leads.icp import FREE_MAIL
from tradeline.leads.models import Enrichment, LeadIn

COMPANIES = Path(__file__).resolve().parents[3] / "evals" / "leads" / "companies"
MAX_PAGE_CHARS = 8000

_HOSTNAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")


@dataclass(frozen=True)
class CompanyPage:
    url: str
    text: str


class EnrichmentError(Exception):
    """The page could not be fetched; the lead is scored without it."""


class BlockedTarget(EnrichmentError):
    """The target failed the SSRF policy and was never contacted."""


class Provider(Protocol):
    def fetch(self, domain: str) -> CompanyPage | None:
        """The company's homepage as text, or None if it has none."""
        ...


def check_hostname(host: str) -> str:
    host = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise BlockedTarget(f"{host}: IP literals are not fetched")
    if not _HOSTNAME.match(host):
        raise BlockedTarget(f"{host!r} is not a public hostname")
    return host


class FixtureProvider:
    """Company pages from ``<root>/<domain>.md``: the offline provider for evals and tests."""

    def __init__(self, root: Path = COMPANIES) -> None:
        self.root = root

    def fetch(self, domain: str) -> CompanyPage | None:
        domain = check_hostname(domain)  # also stops path traversal through the file name
        path = self.root / f"{domain}.md"
        if not path.is_file():
            return None
        return CompanyPage(url=f"https://{domain}/", text=path.read_text("utf-8")[:MAX_PAGE_CHARS])


Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise EnrichmentError(f"{host} does not resolve: {exc}") from None
    return sorted({str(info[4][0]) for info in infos})


def check_address(addr: str) -> None:
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        raise BlockedTarget(f"refusing non-public address {addr}")


def _same_site(a: str, b: str) -> bool:
    """apex <-> www is the one redirect almost every homepage does; anything else is another host."""
    return a.removeprefix("www.") == b.removeprefix("www.")


class WebProvider:
    def __init__(self, *, resolver: Resolver = system_resolver, client: httpx.Client | None = None,
                 timeout: float = 5.0, max_bytes: int = 512_000, max_redirects: int = 3) -> None:
        self.resolver = resolver
        self.client = client or httpx.Client(timeout=timeout, follow_redirects=False)
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects

    def fetch(self, domain: str) -> CompanyPage | None:
        return self.fetch_url(f"https://{check_hostname(domain)}/")

    def fetch_url(self, url: str) -> CompanyPage | None:
        origin: str | None = None
        for _ in range(self.max_redirects + 1):
            host, addr, path = self._vet(url)
            origin = origin or host
            if not _same_site(host, origin):
                raise BlockedTarget(f"redirect to another host ({host}) refused")
            pinned = f"https://{f'[{addr}]' if ':' in addr else addr}{path}"
            try:
                with self.client.stream(
                    "GET", pinned, timeout=self.timeout, follow_redirects=False,
                    headers={"Host": host, "Accept": "text/html,text/plain", "User-Agent": "tradeline-leads/0.1"},
                    extensions={"sni_hostname": host},  # TLS SNI + certificate check use the real name
                ) as resp:
                    if resp.is_redirect:
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    if resp.status_code == 404:
                        return None
                    if resp.status_code >= 400:
                        raise EnrichmentError(f"{host} answered HTTP {resp.status_code}")
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if ctype not in ("text/html", "text/plain", "application/xhtml+xml"):
                        raise EnrichmentError(f"{host} returned {ctype or 'no content type'}, not a web page")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) >= self.max_bytes:
                            break
                    raw = bytes(body[: self.max_bytes]).decode(resp.encoding or "utf-8", errors="replace")
            except httpx.HTTPError as exc:
                raise EnrichmentError(f"{host}: {type(exc).__name__}") from None
            text = html_to_text(raw) if ctype != "text/plain" else raw
            return CompanyPage(url=url, text=text[:MAX_PAGE_CHARS])
        raise EnrichmentError("too many redirects")

    def _vet(self, url: str) -> tuple[str, str, str]:
        """Check one URL against the policy; returns (host, vetted address, path+query)."""
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise BlockedTarget(f"only https is fetched, not {parts.scheme or 'a bare host'}")
        if parts.username or parts.password:
            raise BlockedTarget("credentials in URL")
        try:
            port = parts.port
        except ValueError:
            raise BlockedTarget("invalid port") from None
        if port not in (None, 443):
            raise BlockedTarget(f"port {port} is not fetched")
        host = check_hostname(parts.hostname or "")
        addrs = self.resolver(host)
        if not addrs:
            raise EnrichmentError(f"{host} does not resolve")
        for addr in addrs:  # all of them: a mixed answer is a rebinding trick
            check_address(addr)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return host, addrs[0], path


class _TextExtractor(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "iframe", "object"})
    BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
                       "header", "footer", "title", "ul", "ol", "table"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        elif tag == "meta":
            a = dict(attrs)
            if (a.get("name") or "").lower() == "description" and a.get("content"):
                self.parts.append(f"\n{a['content']}\n")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """Visible text only: scripts, styles and comments are dropped; one line per block."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def enrich(lead: LeadIn, provider: Provider) -> Enrichment:
    """Look up the company behind the sender's address.

    We enrich the email domain, not the typed website: the reply goes to that
    address, so it is the one claim a sender cannot fake without hurting
    themselves. Free-mail senders get no lookup at all.
    """
    domain = lead.email_domain
    if domain in FREE_MAIL:
        return Enrichment(skipped="free-mail address: no company domain to look up")
    try:
        page = provider.fetch(domain)
    except EnrichmentError as exc:
        return Enrichment(domain=domain, skipped=str(exc))
    if page is None:
        return Enrichment(domain=domain, skipped="no company page found")
    return Enrichment(domain=domain, url=page.url, text=page.text)
