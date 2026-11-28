import socket

import pytest
from astrbot_plugin_browser.browser_security import NetworkGuard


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
