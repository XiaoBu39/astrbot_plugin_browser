import asyncio
import socket

import pytest
from astrbot_plugin_browser.browser_security import NetworkGuard, PageRequestGuard
from playwright.async_api import Error as PlaywrightError


def fake_resolver(*addresses):
    async def resolve(host):
        resolve.calls.append(host)
        if isinstance(addresses[0], Exception):
            raise addresses[0]
        return list(addresses)

    resolve.calls = []
    return resolve


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.1.2.3:8080/",
        "http://10.1.2.3/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fd00:ec2::254]/",
        "http://[fe80::1]/",
        "http://[64:ff9b::7f00:1]/",
    ],
)
async def test_literal_internal_addresses_are_blocked(url):
    allowed, reason = await NetworkGuard().check(url)
    assert allowed is False
    assert "内部地址" in reason


@pytest.mark.parametrize(
    "url",
    ["http://8.8.8.8/", "https://1.1.1.1/", "https://[2606:4700:4700::1111]/"],
)
async def test_literal_public_addresses_are_allowed(url):
    assert await NetworkGuard().check(url) == (True, "")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://LocalHost./",
        "http://metadata.google.internal/",
        "http://app.localhost/",
    ],
)
async def test_internal_hostnames_are_blocked_without_resolution(url):
    resolver = fake_resolver("8.8.8.8")
    allowed, reason = await NetworkGuard(resolver=resolver).check(url)
    assert allowed is False
    assert "内部主机" in reason
    assert resolver.calls == []


async def test_hostname_resolving_to_private_address_is_blocked():
    resolver = fake_resolver("93.184.216.34", "10.0.0.5")
    allowed, reason = await NetworkGuard(resolver=resolver).check(
        "https://example.com/"
    )
    assert allowed is False
    assert "10.0.0.5" in reason
    assert resolver.calls == ["example.com"]


async def test_hostname_resolving_to_public_address_is_allowed():
    resolver = fake_resolver("93.184.216.34")
    assert await NetworkGuard(resolver=resolver).check("https://example.com/") == (
        True,
        "",
    )


async def test_unresolvable_hostname_is_allowed_and_not_cached():
    resolver = fake_resolver(socket.gaierror("no such host"))
    guard = NetworkGuard(resolver=resolver)
    assert await guard.check("https://missing.example/") == (True, "")
    assert await guard.check("https://missing.example/") == (True, "")
    assert resolver.calls == ["missing.example", "missing.example"]


async def test_resolution_result_is_cached_briefly():
    resolver = fake_resolver("10.0.0.5")
    guard = NetworkGuard(resolver=resolver)
    first = await guard.check("https://cached.example/")
    second = await guard.check("https://cached.example/")
    assert first == second == (False, first[1])
    assert resolver.calls == ["cached.example"]


async def test_disabled_guard_permits_everything():
    assert await NetworkGuard(enabled=False).check("http://127.0.0.1/") == (True, "")


class FakeCDPSession:
    def __init__(self):
        self.sent = []
        self.handlers = {}
        self.detached = False

    async def send(self, method, params):
        self.sent.append((method, params))

    def on(self, event, handler):
        self.handlers[event] = handler

    async def detach(self):
        self.detached = True


class FailingCDPSession(FakeCDPSession):
    def __init__(self):
        super().__init__()
        self.failures = 0

    async def send(self, method, params):
        if method == "Fetch.enable":
            self.failures += 1
            raise PlaywrightError("Browser context management is not supported")
        await super().send(method, params)


class FakePage:
    def __init__(self, context):
        self.context = context
        self.listeners = {}
        self.closed = False

    def is_closed(self):
        return self.closed

    def on(self, event, handler):
        self.listeners[event] = handler

    def remove_listener(self, event, handler):
        if self.listeners.get(event) is handler:
            del self.listeners[event]


class FakeContext:
    def __init__(self, session_factory=FakeCDPSession):
        self.pages = []
        self.listeners = {}
        self.sessions = []
        self.session = session_factory()
        self.session_factory = session_factory

    def on(self, event, handler):
        self.listeners[event] = handler

    async def new_cdp_session(self, page):
        session = self.session_factory()
        self.sessions.append(session)
        self.session = session
        return session


async def test_page_guard_enables_cdp_fetch_for_every_page():
    context = FakeContext()
    guard = PageRequestGuard(NetworkGuard())
    await guard.attach_context(context)
    await guard.ensure_page(FakePage(context))
    assert context.session.sent[0][0] == "Fetch.enable"
    assert "page" in context.listeners
    assert "Fetch.requestPaused" in context.session.handlers


async def test_page_guard_registers_one_session_per_page():
    context = FakeContext()
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    await guard.ensure_page(page)
    await guard.ensure_page(page)
    assert len(context.sessions) == 1


async def test_page_guard_attaches_one_session_under_concurrent_ensure():
    class SlowContext(FakeContext):
        def __init__(self):
            super().__init__()
            self.gate = asyncio.Event()

        async def new_cdp_session(self, page):
            session = self.session_factory()
            self.sessions.append(session)
            self.session = session
            await self.gate.wait()
            return session

    context = SlowContext()
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    first = asyncio.create_task(guard.ensure_page(page))
    await asyncio.sleep(0)
    second = asyncio.create_task(guard.ensure_page(page))
    await asyncio.sleep(0)
    context.gate.set()
    await asyncio.gather(first, second)
    assert len(context.sessions) == 1
    assert guard._locks == {}


async def test_page_guard_releases_cdp_session_when_page_closes():
    context = FakeContext()
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    await guard.ensure_page(page)
    guard.record("http://10.0.0.1/", "原因", page)
    page.closed = True
    await page.listeners["close"]()
    assert context.sessions[0].detached
    assert guard._sessions == {}
    assert guard._locks == {}
    assert guard._latest == {}
    await guard.ensure_page(FakePage(context))
    assert context.sessions[1].sent[0][0] == "Fetch.enable"


async def test_page_guard_detaches_session_when_enable_fails():
    context = FakeContext(FailingCDPSession)
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    await guard.ensure_page(page)
    assert context.sessions[0].detached
    assert guard._sessions == {}
    assert page.listeners == {}
    await guard.ensure_page(page)
    assert len(context.sessions) == 2


class CancellingCDPSession(FakeCDPSession):
    async def send(self, method, params):
        if method == "Fetch.enable":
            raise asyncio.CancelledError
        await super().send(method, params)


async def test_page_guard_cleans_up_when_enable_is_cancelled():
    context = FakeContext(CancellingCDPSession)
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    with pytest.raises(asyncio.CancelledError):
        await guard.ensure_page(page)
    assert context.sessions[0].detached
    assert guard._sessions == {}
    assert guard._locks == {}
    assert page.listeners == {}


async def test_page_guard_skips_closed_pages():
    context = FakeContext()
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(context)
    page.closed = True
    await guard.ensure_page(page)
    assert context.sessions == []


async def test_page_guard_blocks_internal_targets_before_request():
    guard = PageRequestGuard(NetworkGuard())
    context = FakeContext()
    await guard.handle_request(
        context.session,
        {"requestId": "1", "request": {"url": "http://[::1]:8080/secret"}},
    )
    assert context.session.sent == [
        (
            "Fetch.failRequest",
            {"requestId": "1", "errorReason": "BlockedByClient"},
        )
    ]
    assert "::1" in guard.blocked[0]
    assert guard.blocked_count == 1


async def test_page_guard_keeps_only_recent_block_records():
    guard = PageRequestGuard(NetworkGuard())
    for index in range(7):
        await guard.handle_request(
            FakeCDPSession(),
            {"requestId": str(index), "request": {"url": f"http://10.0.0.{index}/"}},
        )
    assert [item.split("（")[0] for item in guard.blocked] == [
        f"http://10.0.0.{index}/" for index in range(2, 7)
    ]
    assert guard.blocked_count == 7


async def test_page_guard_allows_public_and_non_http_requests():
    guard = PageRequestGuard(NetworkGuard())
    context = FakeContext()
    for request_id, url in (
        ("1", "https://93.184.216.34/"),
        ("2", "data:text/html,guarded"),
    ):
        await guard.handle_request(
            context.session, {"requestId": request_id, "request": {"url": url}}
        )
    assert context.session.sent == [
        ("Fetch.continueRequest", {"requestId": "1"}),
        ("Fetch.continueRequest", {"requestId": "2"}),
    ]
    assert guard.blocked == []
    assert guard.blocked_count == 0


async def test_page_guard_fails_closed_on_unparseable_url():
    guard = PageRequestGuard(NetworkGuard())
    session = FakeCDPSession()
    await guard.handle_request(
        session, {"requestId": "1", "request": {"url": "http://[::1"}}
    )
    assert session.sent == [
        (
            "Fetch.failRequest",
            {"requestId": "1", "errorReason": "BlockedByClient"},
        )
    ]
    assert guard.blocked_count == 1
    assert "无法解析网址" in guard.blocked[0]


async def test_block_message_only_reports_records_of_the_same_page():
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(FakeContext())
    other = FakePage(FakeContext())
    guard.record("http://10.0.0.1/", "原因", other)
    assert guard.block_message(page, 0) is None
    guard.record("http://10.0.0.2/", "原因", page)
    assert guard.block_message(page, 1) == "http://10.0.0.2/（原因）"
    assert guard.block_message(page, 2) is None
    assert guard.block_message(other, 0) == "http://10.0.0.1/（原因）"


async def test_block_message_survives_display_record_eviction():
    guard = PageRequestGuard(NetworkGuard())
    page = FakePage(FakeContext())
    other = FakePage(FakeContext())
    guard.record("http://10.0.0.2/", "原因", page)
    for index in range(6):
        guard.record(f"http://10.0.1.{index}/", "原因", other)
    assert len(guard.blocked) == 5
    assert guard.block_message(page, 0) == "http://10.0.0.2/（原因）"
    assert guard.block_message(other, 1) == "http://10.0.1.5/（原因）"


async def test_page_guard_fails_closed_when_check_raises():
    class BrokenGuard(NetworkGuard):
        async def check(self, url):
            raise RuntimeError("resolver exploded")

    guard = PageRequestGuard(BrokenGuard())
    context = FakeContext()
    await guard.handle_request(
        context.session,
        {"requestId": "1", "request": {"url": "https://public.example/"}},
    )
    assert context.session.sent == [
        (
            "Fetch.failRequest",
            {"requestId": "1", "errorReason": "BlockedByClient"},
        )
    ]
    assert "地址校验失败" in guard.blocked[0]
