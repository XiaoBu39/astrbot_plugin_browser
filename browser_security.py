"""Reject browser requests that target private or internal network addresses."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from urllib.parse import urlsplit

from astrbot.api import logger
from playwright.async_api import BrowserContext, CDPSession, Page
from playwright.async_api import Error as PlaywrightError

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


class _PageLock:
    """Per-page attach lock plus the number of coroutines using it."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0


class PageRequestGuard:
    """Enforce NetworkGuard on every request of the guarded pages.

    Playwright 的 context.route 不会拦截服务端重定向产生的后续请求，
    因此主要防线是页面级 CDP Fetch：每个请求在发出前暂停并校验，
    重定向目标同样会被拦下。CDP 会话要等页面 attach 后再异步建立，
    新页面（尤其是弹窗）的首个请求可能抢在这之前，路由层校验作为兜底。
    """

    def __init__(self, guard: NetworkGuard) -> None:
        self.guard = guard
        self.blocked_count = 0
        self._records: list[tuple[int, Page | None, str]] = []
        self._latest: dict[Page | None, tuple[int, str]] = {}
        self._sessions: dict[Page, CDPSession] = {}
        self._locks: dict[Page, _PageLock] = {}

    @property
    def blocked(self) -> list[str]:
        return [text for _, _, text in self._records]

    async def attach_context(self, context: BrowserContext) -> None:
        context.on("page", self.ensure_page)
        for page in list(context.pages):
            await self.ensure_page(page)

    async def check(self, url: str) -> tuple[bool, str]:
        return await self.guard.check(url)

    def record(self, url: str, reason: str, page: Page | None = None) -> None:
        self.blocked_count += 1
        text = f"{url[:250]}（{reason}）"
        self._records.append((self.blocked_count, page, text))
        del self._records[:-5]
        # Kept outside the display list so attribution survives its eviction.
        self._latest[page] = (self.blocked_count, text)

    def block_message(self, page: Page, after: int) -> str | None:
        """Latest block recorded for page after the given sequence number."""
        entry = self._latest.get(page)
        if entry is None or entry[0] <= after:
            return None
        return entry[1]

    async def ensure_page(self, page: Page) -> None:
        # Count users so the entry is dropped only once nobody holds or awaits
        # the lock; popping it earlier would let a new caller create a second
        # lock while another caller still waits on the old one.
        slot = self._locks.get(page)
        if slot is None:
            slot = self._locks[page] = _PageLock()
        slot.users += 1
        try:
            async with slot.lock:
                if page in self._sessions or page.is_closed():
                    return
                await self._enable(page)
        finally:
            slot.users -= 1
            if not slot.users:
                self._locks.pop(page, None)

    async def _enable(self, page: Page) -> None:
        try:
            session = await page.context.new_cdp_session(page)
        except PlaywrightError:
            logger.warning("无法为页面启用网络访问守卫", exc_info=True)
            return
        self._sessions[page] = session

        async def closed() -> None:
            if self._sessions.get(page) is session:
                self._sessions.pop(page, None)
            self._latest.pop(page, None)
            with suppress(PlaywrightError):
                await session.detach()

        async def discard() -> None:
            page.remove_listener("close", closed)
            if self._sessions.get(page) is session:
                self._sessions.pop(page, None)
            with suppress(PlaywrightError):
                await session.detach()

        page.on("close", closed)
        session.on("Fetch.requestPaused", self._paused(session))
        try:
            await session.send(
                "Fetch.enable",
                {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
            )
        except PlaywrightError:
            await discard()
            logger.warning("无法启用页面级请求拦截", exc_info=True)
        except BaseException:
            # e.g. the caller timed out: without cleanup the page would stay
            # recorded as guarded even though Fetch may never have been enabled.
            await discard()
            raise

    def _paused(self, session: CDPSession) -> Callable[[dict], Awaitable[None]]:
        async def paused(params: dict) -> None:
            await self.handle_request(session, params)

        return paused

    def _page_for(self, session: CDPSession) -> Page | None:
        for page, current in self._sessions.items():
            if current is session:
                return page
        return None

    async def handle_request(self, session: CDPSession, params: dict) -> None:
        request_id = params["requestId"]
        url = params["request"]["url"]
        allowed, reason = True, ""
        try:
            scheme = urlsplit(url).scheme.lower()
        except ValueError:
            # Unparseable targets must not stay paused forever.
            allowed, reason = False, "无法解析网址。"
        else:
            if scheme in {"http", "https"}:
                try:
                    allowed, reason = await self.guard.check(url)
                except Exception:
                    logger.warning("网络访问守卫校验失败: %s", url, exc_info=True)
                    allowed, reason = False, "地址校验失败。"
        if allowed:
            await self._reply(
                session, "Fetch.continueRequest", {"requestId": request_id}
            )
            return
        self.record(url, reason, self._page_for(session))
        await self._reply(
            session,
            "Fetch.failRequest",
            {"requestId": request_id, "errorReason": "BlockedByClient"},
        )

    @staticmethod
    async def _reply(session: CDPSession, method: str, params: dict) -> None:
        try:
            await session.send(method, params)
        except PlaywrightError:
            pass
