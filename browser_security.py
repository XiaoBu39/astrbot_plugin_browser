"""Reject browser requests that target private or internal network addresses."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

Resolver = Callable[[str], Awaitable[list[str]]]

BLOCKED_IPV4_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
    )
)
BLOCKED_IPV6_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "::/128",
        "::/96",
        "::1/128",
        "100::/64",
        "2001::/32",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)
DANGEROUS_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "kubernetes.default",
        "kubernetes.default.svc",
        "kubernetes.default.svc.cluster.local",
    }
)
CACHE_TTL_SECONDS = 60.0
CACHE_LIMIT = 1024
MAX_RESOLVED_ADDRESSES = 16


async def resolve_host(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.run_in_executor(
        None,
        lambda: socket.getaddrinfo(host, None, type=socket.SOCK_STREAM),
    )
    return [info[4][0] for info in infos]


class NetworkGuard:
    """Block requests to loopback, private, link-local and metadata targets.

    Validation runs on every intercepted request. Hostnames are resolved once and
    cached briefly; the browser resolves them again when connecting, so this
    guard reduces but cannot eliminate DNS rebinding. Pair it with egress
    filtering when the host runs on a network with reachable internal services.
    """

    def __init__(
        self,
        enabled: bool = True,
        resolver: Resolver | None = None,
    ) -> None:
        self.enabled = enabled
        self._resolver = resolver or resolve_host
        self._cache: dict[str, tuple[float, bool, str]] = {}

    async def check(self, url: str) -> tuple[bool, str]:
        """Return whether the URL target may be requested, with a block reason."""
        if not self.enabled:
            return True, ""
        try:
            host = urlsplit(url).hostname
        except ValueError:
            return False, "无法解析网址主机名。"
        if not host:
            return False, "网址缺少主机名。"
        host = host.lower().rstrip(".")
        if host in DANGEROUS_HOSTNAMES or host.endswith(".localhost"):
            return False, f"已阻止访问内部主机 {host}。"
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return await self._check_hostname(host)
        return self._check_address(address, host)

    def _check_address(
        self, address: ipaddress.IPv4Address | ipaddress.IPv6Address, label: str
    ) -> tuple[bool, str]:
        if isinstance(address, ipaddress.IPv6Address):
            if address.ipv4_mapped is not None:
                mapped = address.ipv4_mapped
                allowed, _ = self._check_address(mapped, str(mapped))
                if not allowed:
                    return False, f"已阻止访问内部地址 {label}（IPv4 映射 {mapped}）。"
                return True, ""
            if address in ipaddress.ip_network("64:ff9b::/96"):
                embedded = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
                allowed, _ = self._check_address(embedded, str(embedded))
                if not allowed:
                    return (
                        False,
                        f"已阻止访问内部地址 {label}（NAT64 嵌入 {embedded}）。",
                    )
                return True, ""
            networks = BLOCKED_IPV6_NETWORKS
        else:
            networks = BLOCKED_IPV4_NETWORKS
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
            or any(address in network for network in networks)
        ):
            return False, f"已阻止访问内部地址 {label}。"
        return True, ""

    async def _check_hostname(self, host: str) -> tuple[bool, str]:
        cached = self._cache.get(host)
        if cached is not None and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
            return cached[1], cached[2]
        try:
            addresses = await self._resolver(host)
        except (socket.gaierror, OSError, UnicodeError):
            # Unresolvable names fail in the browser as usual; nothing to block.
            return True, ""
        allowed, reason = True, ""
        for raw in addresses[:MAX_RESOLVED_ADDRESSES]:
            try:
                address = ipaddress.ip_address(raw)
            except ValueError:
                continue
            allowed, reason = self._check_address(address, raw)
            if not allowed:
                reason = f"{reason}（域名 {host} 解析到 {raw}）"
                break
        self._remember(host, allowed, reason)
        return allowed, reason

    def _remember(self, host: str, allowed: bool, reason: str) -> None:
        if len(self._cache) >= CACHE_LIMIT:
            self._cache.clear()
        self._cache[host] = (time.monotonic(), allowed, reason)
