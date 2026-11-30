"""The SSRF guard: a server-side fetch never reaches a private, loopback or link-local address, the
cloud metadata service included, not even through a redirect or a DNS answer that changes; and
a page is capped in size and time.

The test sites run on 127.0.0.1, which the guard refuses. Where a test needs one of them to
stand in for a public site, it lets that one (address, port) through with `allow`, a hook for
tests only; every other address is checked as in production.
"""

from __future__ import annotations

import httpx
import pytest
from web import LONG, Site, article

from deep_research.fetch.fetcher import Fetcher
from deep_research.fetch.guard import Guard, NotPublic, not_public_reason, public_address

PUBLIC_IP = "93.184.215.14"  # a public address (example.com's), never actually connected to here

NOT_PUBLIC = [
    "127.0.0.1", "127.1.2.3", "10.0.0.1", "172.16.5.4", "192.168.1.1", "169.254.169.254", "169.254.0.1",
    "100.64.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "192.0.0.8", "198.18.0.1",
    "::1", "::", "fe80::1", "fd00:ec2::254", "fc00::1", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:169.254.169.254", "::ffff:10.0.0.1",  # IPv4 inside IPv6
    "2002:7f00:1::", "2002:a9fe:a9fe::",  # 6to4 of 127.0.0.1 and 169.254.169.254
    "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
    "not an address",
]


@pytest.mark.parametrize("ip", NOT_PUBLIC)
def test_private_loopback_link_local_and_metadata_addresses_are_not_public(ip):
    assert not public_address(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", PUBLIC_IP, "2606:4700:4700::1111", "::ffff:8.8.8.8"])
def test_public_addresses_are(ip):
    assert public_address(ip)


def fake_dns(table: dict[str, list[str]]):
    def resolver(host: str, port: int) -> list[str]:
        if host in table:
            return table[host]
        return [host]  # an address literal resolves to itself

    return resolver


@pytest.mark.parametrize(
    "url, why",
    [
        ("http://169.254.169.254/latest/meta-data/iam/security-credentials/", "not a public address"),
        ("http://127.0.0.1:80/", "not a public address"),
        ("http://localhost/", "not a public address"),
        ("http://[::1]/", "not a public address"),
        ("http://[fd00:ec2::254]/latest/meta-data/", "not a public address"),
        ("http://metadata.internal/", "not a public address"),
        ("http://rebind.test/", "not a public address"),  # one public and one private answer: refused
        ("http://example.org:8080/", "port 8080"),
        ("http://example.org:22/", "port 22"),
        ("file:///etc/passwd", "only http and https"),
        ("gopher://example.org/", "only http and https"),
        ("http://user:secret@example.org/", "user name or password"),
    ],
)
def test_check_url_refuses_what_is_not_public(url, why):
    guard = Guard(resolver=fake_dns({
        "localhost": ["127.0.0.1", "::1"], "metadata.internal": ["169.254.169.254"],
        "rebind.test": [PUBLIC_IP, "10.0.0.5"], "example.org": [PUBLIC_IP],
    }))
    reason = guard.check_url(url)
    assert reason and why in reason


def test_check_url_lets_a_public_page_through():
    guard = Guard(resolver=fake_dns({"example.org": [PUBLIC_IP]}))
    assert guard.check_url("https://example.org/page") is None
    assert guard.check_url("http://example.org:80/page") is None


def guarded_fetcher(guard: Guard, **kw) -> Fetcher:
    return Fetcher(guard.client(), per_host_delay=0.0, check=guard.check_url, **kw)


def test_a_page_on_this_machine_is_never_requested():
    site = Site({"/page": (200, "text/html", article("Local", [LONG * 3]))})
    try:
        port = site.server.server_address[1]
        result = guarded_fetcher(Guard()).fetch(site.url("/page"))
        assert result.status == "not_public" and f"port {port}" in result.error
        # Even with the port allowed, the address is refused.
        result = guarded_fetcher(Guard(ports=frozenset({80, 443, port}))).fetch(site.url("/page"))
        assert result.status == "not_public" and "127.0.0.1 is not a public address" in result.error
        assert site.hits == []  # not even robots.txt was asked for
    finally:
        site.close()


def test_every_redirect_is_checked_again():
    other = Site({"/secret": (200, "text/html", article("Internal", [LONG * 3]))})
    site = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n"),
        "/to-metadata": (302, "text/html", b"", {"Location": "http://169.254.169.254/latest/meta-data/"}),
        "/to-local": (301, "text/html", b"", {"Location": other.url("/secret")}),
        "/to-ok": (307, "text/html", b"", {"Location": "/ok"}),
        "/ok": (200, "text/html", article("Fine", [LONG * 3])),
    })
    port = site.server.server_address[1]
    guard = Guard(allow=frozenset({("127.0.0.1", port)}))  # this one test site stands in for a public one
    fetcher = guarded_fetcher(guard)
    try:
        meta = fetcher.fetch(site.url("/to-metadata"))
        assert meta.status == "not_public" and "169.254.169.254" in meta.error and meta.final_url.startswith("http://169.254.169.254/")
        local = fetcher.fetch(site.url("/to-local"))
        assert local.status == "not_public" and other.hits == []
        ok = fetcher.fetch(site.url("/to-ok"))
        assert ok.status == "ok" and ok.final_url == site.url("/ok")
    finally:
        site.close()
        other.close()


def test_the_connection_itself_is_checked_when_dns_changes_its_answer():
    """DNS rebinding: the name passes the first check, then resolves to a private address when the connection is made."""
    answers = iter([[PUBLIC_IP], ["169.254.169.254"]])
    guard = Guard(resolver=lambda host, port: next(answers))
    assert guard.check_url("http://rebind.test/") is None  # the first answer was public
    with pytest.raises(httpx.ConnectError) as caught:
        guard.client().get("http://rebind.test/latest/meta-data/")
    assert isinstance(caught.value.__cause__, NotPublic) and "169.254.169.254" in not_public_reason(caught.value)


def test_environment_proxies_are_ignored(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    with pytest.raises(httpx.ConnectError) as caught:
        Guard().client().get("http://127.0.0.1:80/")
    assert not_public_reason(caught.value)  # refused by the guard, not sent to the proxy


def test_size_and_time_are_capped():
    site = Site({
        "/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n"),
        "/big": (200, "text/html", b"<p>" + b"x" * 300_000 + b"</p>"),
        "/slow": (200, "text/html", [b"<html><body><p>" + b"word " * 40] + [b"word " * 40] * 8 + [b"</p></body></html>"]),
    })
    guard = Guard(allow=frozenset({("127.0.0.1", site.server.server_address[1])}))
    try:
        big = guarded_fetcher(guard, max_bytes=100_000).fetch(site.url("/big"))
        assert big.status == "too_large"
        slow = guarded_fetcher(guard, max_seconds=1.0).fetch(site.url("/slow"))
        assert slow.status == "unavailable" and "took longer than 1 s" in slow.error
    finally:
        site.close()
