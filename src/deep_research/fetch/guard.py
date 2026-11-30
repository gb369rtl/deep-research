"""Server-side fetches that cannot reach the server's own network (an SSRF guard).

The hosted version fetches pages that a visitor lists. Without a guard, an
address such as http://169.254.169.254/latest/meta-data/ (the cloud metadata
service), http://localhost:8000/ or a host on the private network would be read
by the server and shown back to the visitor as a passage.

Two checks, both needed:

- **Before a fetch** (`Guard.check_url`): only http and https, only ports 80 and
  443, no user name or password in the address, and every address the host
  name resolves to must be public. A refusal becomes the page status
  `not_public`, with the reason.
- **At every connection** (`GuardedBackend`, the network layer under httpx):
  the host is resolved again, every address checked, and the connection is made
  to the address that was checked. This covers each redirect hop and the
  robots.txt fetch, and a DNS answer that changes between the first check and
  the connection (DNS rebinding) cannot slip through.

Public means globally routable: not private, loopback, link-local (which
includes 169.254.169.254), carrier-grade NAT, multicast, reserved or
unspecified, in IPv4 or IPv6, including IPv4 addresses carried inside IPv6
ones (mapped, 6to4, Teredo, NAT64). Proxies from the environment are ignored,
so a fetch cannot be routed around the check. The fetcher adds the size and
time caps (`Fetcher(max_bytes=..., max_seconds=...)`).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpcore
import httpx

PORTS = frozenset({80, 443})
# Not public, beyond what the ipaddress module already treats as not global.
BLOCKED = tuple(
    ipaddress.ip_network(n)
    for n in (
        "169.254.169.254/32",  # the EC2 (and most clouds') instance metadata service, named for clarity
        "100.64.0.0/10",  # carrier-grade NAT
        "192.0.0.0/24",  # IETF protocol assignments
        "198.18.0.0/15",  # benchmarking
        "fd00:ec2::254/128",  # the EC2 metadata service over IPv6
    )
)
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class NotPublic(httpcore.ConnectError):
    """A connection was refused because the address is not public; httpx raises it as httpx.ConnectError."""


def public_address(ip: str) -> bool:
    """True when `ip` is a globally routable unicast address."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        inner = [addr.ipv4_mapped, addr.sixtofour, addr.teredo[1] if addr.teredo else None]
        if addr in NAT64:
            inner.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        if any(a is not None and not public_address(str(a)) for a in inner):
            return False
        if addr.ipv4_mapped is not None:
            return True  # the mapped IPv4 address was public
    if any(addr in net for net in BLOCKED):
        return False
    return addr.is_global and not (
        addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified
    )


def resolve(host: str, port: int) -> list[str]:
    """Every address `host` resolves to, in the resolver's order."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


@dataclass(frozen=True)
class Guard:
    """The rules for one fetcher. `allow` lists (address, port) pairs let through anyway: for tests only."""

    resolver: Callable[[str, int], list[str]] = resolve
    ports: frozenset[int] = PORTS
    allow: frozenset[tuple[str, int]] = field(default_factory=frozenset)

    def addresses(self, host: str, port: int) -> list[str]:
        """The addresses to connect to; raises NotPublic when the port or any address is not allowed."""
        host = host.strip("[]")
        if port not in self.ports and not any(p == port for _, p in self.allow):
            raise NotPublic(f"port {port} is not fetched; only 80 and 443")
        try:
            found = self.resolver(host, port)
        except OSError as exc:
            raise httpcore.ConnectError(f"{host} does not resolve ({exc})") from exc
        if not found:
            raise httpcore.ConnectError(f"{host} does not resolve")
        for ip in found:
            if (ip, port) not in self.allow and not public_address(ip):
                shown = host if host == ip else f"{host} ({ip})"
                raise NotPublic(f"{shown} is not a public address")
        return found

    def check_url(self, url: str) -> str | None:
        """None when `url` may be fetched, else the reason in a few words."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return "not a valid address"
        if parts.scheme not in ("http", "https"):
            return "only http and https addresses are fetched"
        if parts.username or parts.password:
            return "addresses with a user name or password are not fetched"
        if not parts.hostname:
            return "the address has no host"
        try:
            self.addresses(parts.hostname, port or (443 if parts.scheme == "https" else 80))
        except NotPublic as exc:
            return str(exc)
        except httpcore.ConnectError:
            return None  # the fetch itself will fail and say so
        return None

    def backend(self) -> GuardedBackend:
        return GuardedBackend(self)

    def client(self, timeout: httpx.Timeout | float = httpx.Timeout(15.0, connect=5.0)) -> httpx.Client:
        """An httpx client whose every connection goes through this guard; environment proxies are ignored."""
        transport = httpx.HTTPTransport(retries=0)
        pool = transport._pool  # httpx builds its connection pool here; the guard replaces its network layer
        if not hasattr(pool, "_network_backend"):  # pragma: no cover - fails loudly if httpcore changes
            raise RuntimeError("httpcore's ConnectionPool has no _network_backend; the SSRF guard cannot be installed")
        pool._network_backend = self.backend()
        return httpx.Client(transport=transport, timeout=timeout, trust_env=False, follow_redirects=False)


class GuardedBackend(httpcore.NetworkBackend):
    """httpcore's network layer, connecting only to addresses the guard has just checked."""

    def __init__(self, guard: Guard):
        self._guard = guard
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
        socket_options: Iterable[tuple] | None = None,
    ) -> httpcore.NetworkStream:
        last: Exception | None = None
        for ip in self._guard.addresses(host, port):
            try:
                return self._inner.connect_tcp(ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
            except httpcore.ConnectError as exc:
                last = exc
        raise last or httpcore.ConnectError(f"could not connect to {host}")

    def connect_unix_socket(self, path: str, timeout: float | None = None, socket_options: Iterable[tuple] | None = None) -> httpcore.NetworkStream:
        raise NotPublic("unix sockets are not fetched")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def not_public_reason(exc: BaseException) -> str | None:
    """The guard's reason when `exc` (an httpx error) comes from a refused connection, else None."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, NotPublic):
            return str(seen)
        seen = seen.__cause__ or seen.__context__
    return None
