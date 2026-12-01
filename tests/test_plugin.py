import asyncio
import base64
import json
from copy import copy, deepcopy
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot_plugin_browser.agent_browser import AgentBrowserError, BrowserResult
from astrbot_plugin_browser.main import BrowserPlugin
from astrbot_plugin_browser.service import BrowserServiceError

BASE_TOOLS = {
    "browser_mode",
    "browser_open",
    "browser_close",
    "browser_observe",
    "browser_screenshot",
    "browser_click",
    "browser_hover",
    "browser_fill",
    "browser_press",
    "browser_select",
    "browser_scroll",
    "browser_wait",
    "browser_tabs",
}
STANDARD_TOOLS = BASE_TOOLS | {
    "browser_drag",
    "browser_upload",
    "browser_download",
    "browser_extract",
    "browser_dialog",
    "browser_state",
}
FULL_TOOLS = STANDARD_TOOLS | {
    "browser_network",
    "browser_intercept",
    "browser_emulate",
    "browser_evaluate",
}


@pytest.fixture(autouse=True)
def plugin_data_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "astrbot_plugin_browser.main.StarTools.get_data_dir", lambda name: tmp_path
    )


def test_plugin_owns_one_configured_service():
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {
            "browser": {
                "browser_executable": "",
                "viewport_width": 1600,
                "viewport_height": 900,
                "max_concurrent_sessions": 3,
                "queue_timeout": 20,
                "startup_timeout": 15,
                "idle_shutdown_enabled": True,
                "idle_shutdown_timeout": 2400,
            },
        },
    )

    assert plugin.render_enabled is True
    assert plugin._service.viewport == {"width": 1600, "height": 900}
    assert plugin.agent.viewport == {"width": 1600, "height": 900}
    assert plugin._service.max_concurrent_sessions == 3
    assert plugin._service.queue_timeout == 20
    assert plugin._service.startup_timeout == 15
    assert plugin._service.idle_shutdown_enabled is True
    assert plugin._service.idle_shutdown_timeout == 2400
    assert plugin.service.ready is plugin._service.ready
    assert not hasattr(plugin.service, "operation")
    assert not hasattr(plugin.service, "initialize")
    assert not hasattr(plugin.service, "close")


def test_plugin_rejects_unknown_settings():
    with pytest.raises(BrowserServiceError, match="未知插件配置"):
        BrowserPlugin(SimpleNamespace(), {"unrecognized": True})


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({"render": None}, "render 必须是配置对象"),
        ({"render": False}, "render 必须是配置对象"),
        ({"render": []}, "render 必须是配置对象"),
        ({"render": {"unknown": True}}, "未知共享渲染配置.*render.unknown"),
        ({"render": {"enabled": "false"}}, "render.enabled 必须是布尔值"),
        ({"render": {"enabled": 0}}, "render.enabled 必须是布尔值"),
        ({"render": {"enabled": None}}, "render.enabled 必须是布尔值"),
    ],
)
def test_plugin_rejects_invalid_render_settings(config, error):
    with pytest.raises(BrowserServiceError, match=error):
        BrowserPlugin(SimpleNamespace(), config)


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({"browser_executable": ""}, "未知插件配置.*browser_executable"),
        ({"max_concurrent_sessions": 2}, "未知插件配置.*max_concurrent_sessions"),
        ({"queue_timeout": 20}, "未知插件配置.*queue_timeout"),
        ({"startup_timeout": 15}, "未知插件配置.*startup_timeout"),
        ({"browser": None}, "browser 必须是配置对象"),
        ({"browser": []}, "browser 必须是配置对象"),
        ({"browser": {"unknown": 1}}, "未知浏览器基础配置.*browser.unknown"),
        (
            {"browser": {"idle_shutdown_enabled": 1}},
            "idle_shutdown_enabled 必须是布尔值",
        ),
        (
            {"browser": {"idle_shutdown_timeout": 0}},
            "idle_shutdown_timeout 必须是",
        ),
    ],
)
def test_plugin_rejects_flat_or_invalid_browser_settings(config, error):
    with pytest.raises(BrowserServiceError, match=error):
        BrowserPlugin(SimpleNamespace(), config)


def test_plugin_reads_grouped_browser_use_settings():
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {
            "browser_use": {
                "enabled": False,
                "tool_level": "standard",
                "max_sessions": 2,
                "idle_timeout": 120,
                "action_timeout": 10,
                "user_whitelist": [" alice ", "bob", "alice"],
            }
        },
    )
    assert plugin.browser_use_enabled is False
    assert plugin.agent.tool_level == "standard"
    assert plugin.agent.max_sessions == 2
    assert plugin.agent.idle_timeout == 120
    assert plugin.agent.action_timeout == 10
    assert plugin.user_whitelist == {"alice", "bob"}


@pytest.mark.parametrize("value", [None, 0, 1, "false", []])
def test_plugin_rejects_invalid_history_compaction_setting(value):
    with pytest.raises(BrowserServiceError, match="compact_history 必须是布尔值"):
        BrowserPlugin(SimpleNamespace(), {"browser_use": {"compact_history": value}})


def test_plugin_reads_allow_private_network_setting():
    default_plugin = BrowserPlugin(SimpleNamespace(), {})
    assert default_plugin.agent.allow_private_network is False
    assert default_plugin.agent.network_guard.enabled is True

    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"allow_private_network": True}}
    )
    assert plugin.agent.allow_private_network is True
    assert plugin.agent.network_guard.enabled is False


@pytest.mark.parametrize("value", [None, 0, 1, "false", []])
def test_plugin_rejects_invalid_allow_private_network_setting(value):
    with pytest.raises(BrowserServiceError, match="allow_private_network 必须是布尔值"):
        BrowserPlugin(
            SimpleNamespace(), {"browser_use": {"allow_private_network": value}}
        )


@pytest.mark.parametrize(
    "config",
    [
        {"browser": {"viewport_width": True, "viewport_height": 720}},
        {"browser": {"viewport_width": 0, "viewport_height": 720}},
        {"browser": {"viewport_width": 319, "viewport_height": 720}},
        {"browser": {"viewport_width": 1280, "viewport_height": 239}},
        {"browser": {"viewport_width": 8192, "viewport_height": 8192}},
    ],
)
def test_plugin_falls_back_to_default_viewport_on_invalid_settings(config):
    plugin = BrowserPlugin(SimpleNamespace(), config)
    assert plugin._service.viewport == {"width": 1280, "height": 720}
    assert plugin.agent.viewport == {"width": 1280, "height": 720}


def test_plugin_accepts_configured_minimum_viewport():
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {"browser": {"viewport_width": 320, "viewport_height": 240}},
    )
    assert plugin._service.viewport == {"width": 320, "height": 240}
    assert plugin.agent.viewport == {"width": 320, "height": 240}


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({"max_agent_sessions": 2}, "未知插件配置.*max_agent_sessions"),
        ({"agent_idle_timeout": 120}, "未知插件配置.*agent_idle_timeout"),
        ({"agent_action_timeout": 10}, "未知插件配置.*agent_action_timeout"),
        ({"browser_use": None}, "browser_use 必须是配置对象"),
        ({"browser_use": False}, "browser_use 必须是配置对象"),
        ({"browser_use": {"unknown": True}}, "未知 BrowserUse 配置"),
        ({"browser_use": {"enabled": "false"}}, "enabled 必须是布尔值"),
        ({"browser_use": {"enabled": 0}}, "enabled 必须是布尔值"),
        ({"browser_use": {"headed_enabled": 0}}, "headed_enabled 必须是布尔值"),
        ({"browser_use": {"cdp": None}}, "browser_use.cdp 必须是配置对象"),
        ({"browser_use": {"cdp": False}}, "browser_use.cdp 必须是配置对象"),
        ({"browser_use": {"cdp": {"unknown": True}}}, "未知 CDP 配置"),
        ({"browser_use": {"cdp_enabled": True}}, "未知 BrowserUse 配置"),
        ({"browser_use": {"cdp": {"enabled": 0}}}, "enabled 必须是布尔值"),
        ({"browser_use": {"cdp": {"auto_connect": True}}}, "未知 CDP 配置"),
        ({"browser_use": {"cdp": {"user_data_dir": None}}}, "user_data_dir 必须是"),
        (
            {"browser_use": {"cdp": {"user_data_dir": "relative"}}},
            "user_data_dir 必须是",
        ),
        ({"browser_use": {"cdp": {"user_id": None}}}, "user_id 必须是"),
        (
            {"browser_use": {"cdp": {"allow_existing_tabs": 1}}},
            "allow_existing_tabs 必须是布尔值",
        ),
        ({"browser_use": {"max_sessions": 0}}, "browser_use.max_sessions"),
        ({"browser_use": {"idle_timeout": 0}}, "browser_use.idle_timeout"),
        ({"browser_use": {"action_timeout": 0}}, "browser_use.action_timeout"),
    ],
)
def test_plugin_rejects_old_or_invalid_browser_use_config(config, error):
    with pytest.raises(BrowserServiceError, match=error):
        BrowserPlugin(SimpleNamespace(), config)


def test_schema_loads_configuration_groups(tmp_path):
    from astrbot.api import AstrBotConfig

    schema = json.loads(
        (Path(__file__).parents[1] / "_conf_schema.json").read_text(encoding="utf-8")
    )
    config = AstrBotConfig(str(tmp_path / "config.json"), schema=schema)
    assert config == {
        "browser": {
            "browser_executable": "",
            "viewport_width": 1280,
            "viewport_height": 720,
            "max_concurrent_sessions": 4,
            "queue_timeout": 30,
            "startup_timeout": 30,
            "idle_shutdown_enabled": False,
            "idle_shutdown_timeout": 1200,
        },
        "render": {"enabled": True},
        "browser_use": {
            "enabled": True,
            "compact_history": True,
            "headed_enabled": True,
            "allow_private_network": False,
            "cdp": {
                "enabled": False,
                "endpoint": "",
                "user_data_dir": "",
                "user_id": "",
                "allow_existing_tabs": True,
            },
            "user_whitelist": [],
            "tool_level": "basic",
            "max_sessions": 4,
            "idle_timeout": 600,
            "action_timeout": 30,
        },
    }
    plugin = BrowserPlugin(SimpleNamespace(), config)
    assert plugin.agent.cdp.endpoint == ""
    assert plugin.render_enabled is True
    assert plugin.browser_use_enabled is True
    assert plugin.agent.tool_level == "basic"
    assert plugin._service.idle_shutdown_enabled is False
    assert plugin._service.idle_shutdown_timeout == 1200
    assert schema["browser"]["items"]["idle_shutdown_timeout"]["condition"] == {
        "idle_shutdown_enabled": True
    }
    assert schema["browser_use"]["items"]["tool_level"]["options"] == [
        "basic",
        "standard",
        "full",
    ]


@pytest.fixture
def tool_manager():
    from astrbot.core.provider.func_tool_manager import FunctionToolManager
    from astrbot.core.provider.register import llm_tools

    manager = FunctionToolManager()
    for tool in llm_tools.func_list:
        if getattr(tool.handler, "__module__", None) == BrowserPlugin.__module__:
            tool = copy(tool)
            tool.handler_module_path = BrowserPlugin.__module__
            manager.func_list.append(tool)
    assert len(manager.func_list) == 23
    return manager


@pytest.mark.parametrize("level", ["basic", "standard", "full"])
async def test_disabled_browser_use_removes_tool_definitions(tool_manager, level):
    from astrbot.api import FunctionTool

    other = FunctionTool(
        name="browser_other_plugin",
        description="Other plugin tool",
        parameters={"type": "object", "properties": {}},
        handler_module_path="other_plugin.main",
    )
    tool_manager.func_list.append(other)
    context = SimpleNamespace(get_llm_tool_manager=lambda: tool_manager)
    plugin = BrowserPlugin(
        context,
        {
            "browser_use": {
                "enabled": False,
                "tool_level": level,
            }
        },
    )
    # AstrBot binds decorator handlers and activation flags before initialize().
    for tool in tool_manager.func_list[:-1]:
        tool.handler = partial(tool.handler, plugin)
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()
    plugin.agent.execute = AsyncMock()
    try:
        await plugin.initialize()
        assert plugin.agent._reaper is None
        assert tool_manager.func_list == [other]
        schemas = tool_manager.get_func_desc_openai_style()
        assert [item["function"]["name"] for item in schemas] == [other.name]
        assert tool_manager.get_func("browser_open") is None
        result = await plugin.browser_screenshot(event())
        assert result.isError
        assert json.loads(result.content[0].text)["error"]["code"] == (
            "BROWSER_USE_DISABLED"
        )
        plugin.agent.execute.assert_not_awaited()
        plugin._service.initialize.assert_awaited_once()
    finally:
        await plugin.terminate()
    plugin._service.close.assert_awaited_once()


async def test_enabled_browser_use_preserves_tool_activation(tool_manager):
    tool_manager.get_func("browser_open").active = False
    context = SimpleNamespace(get_llm_tool_manager=lambda: tool_manager)
    plugin = BrowserPlugin(context, {"browser_use": {"enabled": True}})
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()
    try:
        await plugin.initialize()
        assert plugin.agent._reaper is not None
        assert len(tool_manager.func_list) == 13
        names = {
            item["function"]["name"]
            for item in tool_manager.get_func_desc_openai_style()
        }
        assert len(names) == 12
        assert "browser_open" not in names
        assert "browser_screenshot" in names
    finally:
        await plugin.terminate()


async def test_plugin_lifecycle_delegates_to_service(tool_manager):
    plugin = BrowserPlugin(
        SimpleNamespace(get_llm_tool_manager=lambda: tool_manager), {}
    )
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()

    await plugin.initialize()
    await plugin.terminate()

    plugin._service.initialize.assert_awaited_once()
    plugin._service.close.assert_awaited_once()


@pytest.mark.parametrize("render_enabled", [True, False])
@pytest.mark.parametrize("browser_use_enabled", [True, False])
async def test_render_and_browser_use_switches_are_independent(
    tool_manager, render_enabled, browser_use_enabled
):
    plugin = BrowserPlugin(
        SimpleNamespace(get_llm_tool_manager=lambda: tool_manager),
        {
            "render": {"enabled": render_enabled},
            "browser_use": {"enabled": browser_use_enabled},
        },
    )

    async def initialize_browser():
        plugin._service._browser = Mock(is_connected=Mock(return_value=True))

    plugin._service.initialize = AsyncMock(side_effect=initialize_browser)
    plugin._service.close = AsyncMock()
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    try:
        await plugin.initialize()
        if render_enabled or browser_use_enabled:
            plugin._service.initialize.assert_awaited_once()
            assert plugin._service.ready
        else:
            plugin._service.initialize.assert_not_awaited()
            assert not plugin._service.ready
            assert plugin._service._playwright is None
        assert plugin.service.ready is render_enabled
        assert (plugin.agent._reaper is not None) is browser_use_enabled
        assert bool(tool_manager.func_list) is browser_use_enabled
        result = await plugin.browser_open(event(), url="https://example.test")
        assert result.isError is (not browser_use_enabled)
        if browser_use_enabled:
            plugin.agent.execute.assert_awaited_once()
        else:
            plugin.agent.execute.assert_not_awaited()
    finally:
        await plugin.terminate()
    plugin._service.close.assert_awaited_once()


def event(sender="alice", origin="test:group:one", *, admin=True):
    return SimpleNamespace(
        unified_msg_origin=origin,
        get_sender_id=lambda: sender,
        get_extra=lambda key: None,
        is_admin=lambda: admin,
    )


def observation_messages(call_id, text):
    from astrbot.core.agent.message import Message, ToolCall

    return [
        Message(
            role="assistant",
            tool_calls=[
                ToolCall(
                    id=call_id,
                    function=ToolCall.FunctionBody(
                        name="browser_observe", arguments="{}"
                    ),
                )
            ],
        ),
        Message(
            role="tool",
            tool_call_id=call_id,
            content=json.dumps(
                {
                    "success": True,
                    "observation_id": f"obs_{call_id}",
                    "frames": [{"text": text}],
                }
            ),
        ),
    ]


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "endpoint",
    [None, 123, "ws://127.0.0.1:41063/devtools/page/id", "http://example.com:9222"],
)
async def test_invalid_cdp_address_does_not_prevent_plugin_loading(
    tool_manager, monkeypatch, enabled, endpoint
):
    start = Mock(side_effect=AssertionError("Do not connect an invalid CDP address"))
    monkeypatch.setattr("astrbot_plugin_browser.browser_cdp.async_playwright", start)
    plugin = BrowserPlugin(
        SimpleNamespace(get_llm_tool_manager=lambda: tool_manager),
        {"browser_use": {"cdp": {"enabled": enabled, "endpoint": endpoint}}},
    )
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()
    try:
        await plugin.initialize()
        plugin._service.initialize.assert_awaited_once()
        assert plugin.agent._reaper is not None
        status = await plugin.browser_mode(event(), mode="status")
        assert not status.isError
        assert json.loads(status.content[0].text)["mode"] == "headless"
        result = await plugin.browser_mode(event(), mode="cdp")
        assert result.isError
        assert json.loads(result.content[0].text)["error"]["code"] == (
            "CDP_INVALID_ENDPOINT" if enabled else "CDP_DISABLED"
        )
        assert plugin.agent._cdp_owner is None
        assert not plugin.agent._creating
        start.assert_not_called()
        assert not (await plugin.browser_mode(event(), mode="status")).isError
    finally:
        await plugin.terminate()


@pytest.mark.parametrize(
    ("cdp_settings", "restricted"),
    [
        ({}, False),
        ({"user_id": ""}, False),
        ({"user_id": "  "}, False),
        ({"user_id": " alice "}, True),
    ],
)
@pytest.mark.parametrize("sender", ["alice", "bob"])
@pytest.mark.parametrize("admin", [True, False])
async def test_cdp_requires_admin_and_optional_user_id_on_every_call(
    cdp_settings, restricted, sender, admin, tmp_path
):
    allowed = admin and (not restricted or sender == "alice")
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {
            "browser_use": {
                "cdp": {
                    "enabled": True,
                    "endpoint": "http://localhost:41063/",
                    "user_data_dir": str(tmp_path),
                    **cdp_settings,
                },
                "tool_level": "standard",
                "user_whitelist": ["alice", "bob"],
            }
        },
    )
    assert plugin.agent.cdp.user_data_dir == tmp_path
    assert plugin.agent.cdp.endpoint == "http://localhost:41063/"
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    plugin._import_attachments = AsyncMock(return_value=[])
    current = event(sender=sender, admin=admin)
    try:
        result = await plugin.browser_mode(current, mode="cdp")
        assert result.isError is (not allowed)
        if allowed:
            plugin.agent.execute.assert_awaited_once_with(
                (current.unified_msg_origin, sender),
                "mode",
                mode="cdp",
                cdp_authorized=True,
            )
        else:
            assert (
                json.loads(result.content[0].text)["error"]["code"]
                == "CDP_PERMISSION_DENIED"
            )
            plugin.agent.execute.assert_not_awaited()
        plugin.agent.execute.reset_mock()
        # A later call must check current administrator status, not only entry.
        plugin.agent._sessions[(current.unified_msg_origin, sender)] = SimpleNamespace(
            mode="cdp"
        )
        result = await plugin.browser_upload(current)
        assert result.isError is (not allowed)
        if allowed:
            plugin.agent.execute.assert_awaited_once()
            assert plugin.agent.execute.call_args.kwargs["cdp_authorized"] is True
            plugin._import_attachments.assert_awaited_once()
            plugin.agent.execute.reset_mock()
            plugin._import_attachments.reset_mock()
            current.is_admin = lambda: False
            result = await plugin.browser_upload(current)
            assert result.isError
            assert (
                json.loads(result.content[0].text)["error"]["code"]
                == "CDP_PERMISSION_DENIED"
            )
            plugin.agent.execute.assert_not_awaited()
            plugin._import_attachments.assert_not_awaited()
        else:
            plugin.agent.execute.assert_not_awaited()
            plugin._import_attachments.assert_not_awaited()
    finally:
        plugin.agent._sessions.clear()
        await plugin.terminate()


async def test_tool_uses_event_identity_and_returns_structured_page_state():
    plugin = BrowserPlugin(SimpleNamespace(), {})
    plugin.agent.execute = AsyncMock(
        return_value=BrowserResult({"success": True, "title": "页面"})
    )
    result = await plugin.browser_open(event(), "https://example.com")
    plugin.agent.execute.assert_awaited_once_with(
        ("test:group:one", "alice"), "open", url="https://example.com", new_tab=False
    )
    assert json.loads(result.content[0].text)["title"] == "页面"
    assert not result.isError


async def test_tool_preserves_error_code():
    plugin = BrowserPlugin(SimpleNamespace(), {})
    plugin.agent.execute = AsyncMock(
        side_effect=AgentBrowserError("NO_SESSION", "请先打开网页")
    )
    result = await plugin.browser_observe(event())
    assert result.isError
    assert json.loads(result.content[0].text)["error"] == {
        "code": "NO_SESSION",
        "message": "请先打开网页",
    }


@pytest.mark.parametrize("name", sorted(FULL_TOOLS))
async def test_unauthorized_sender_cannot_access_any_browser_tool(name):
    context = SimpleNamespace(get_using_provider_async=AsyncMock())
    plugin = BrowserPlugin(context, {"browser_use": {"tool_level": "full"}})
    plugin.agent.execute = AsyncMock()
    plugin.agent.require_action = Mock()
    plugin._import_attachments = AsyncMock()
    current = event(admin=False)
    current.send = AsyncMock()
    owner = (current.unified_msg_origin, current.get_sender_id())
    snapshot = {"cookies": [], "origins": []}
    plugin.agent.storage.write_state(owner, snapshot)

    result = await plugin._tool(current, name.removeprefix("browser_"))

    assert result.isError
    assert json.loads(result.content[0].text)["error"]["code"] == "PERMISSION_DENIED"
    plugin.agent.require_action.assert_not_called()
    plugin.agent.execute.assert_not_awaited()
    plugin._import_attachments.assert_not_awaited()
    context.get_using_provider_async.assert_not_awaited()
    current.send.assert_not_awaited()
    assert not plugin.agent._sessions and not plugin.agent.storage.files
    assert plugin.agent.storage.read_state(owner) == snapshot
    assert plugin._service._browser is None and plugin._service._headed_browser is None
    assert not plugin._tool_tasks


@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize(
    "origin", ["test:private:alice", "test:group:one", "test:group:two"]
)
async def test_personal_access_allows_private_and_any_group(admin, origin):
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {"browser_use": {"user_whitelist": [] if admin else ["alice"]}},
    )
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    current = event(origin=origin, admin=admin)
    result = await plugin.browser_open(current, "https://example.com")
    assert not result.isError
    plugin.agent.execute.assert_awaited_once_with(
        (origin, "alice"), "open", url="https://example.com", new_tab=False
    )


@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize(
    "action,args",
    [
        ("mode", {"mode": "headed"}),
        ("evaluate", {"observation_id": "obs_test", "expression": "document.title"}),
        (
            "intercept",
            {"operation": "add", "rule": {"url_pattern": "*", "action": "abort"}},
        ),
        ("state", {"operation": "save"}),
        ("upload", {"operation": "list"}),
        ("download", {"operation": "list"}),
    ],
)
async def test_admin_and_whitelisted_user_have_equal_tool_permissions(
    admin, action, args
):
    plugin = BrowserPlugin(
        SimpleNamespace(),
        {
            "browser_use": {
                "tool_level": "full",
                "user_whitelist": [] if admin else ["alice"],
            }
        },
    )
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    plugin._import_attachments = AsyncMock(return_value=[])
    result = await plugin._tool(event(admin=admin), action, **args)
    assert not result.isError
    plugin.agent.execute.assert_awaited_once_with(
        ("test:group:one", "alice"), action, **args
    )


async def test_authorizing_one_person_does_not_authorize_their_group():
    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"user_whitelist": ["alice", "group-1"]}}
    )
    plugin.agent.execute = AsyncMock()
    current = event(sender="bob", origin="test:group:group-1", admin=False)
    current.get_group_id = Mock(return_value="group-1")
    result = await plugin.browser_open(current, "https://example.com")
    assert json.loads(result.content[0].text)["error"]["code"] == "PERMISSION_DENIED"
    current.get_group_id.assert_not_called()
    plugin.agent.execute.assert_not_awaited()


async def test_access_is_rechecked_on_each_call():
    plugin = BrowserPlugin(SimpleNamespace(), {})
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    current = event()
    assert not (await plugin.browser_mode(current)).isError
    current.is_admin = lambda: False
    result = await plugin.browser_mode(current)
    assert json.loads(result.content[0].text)["error"]["code"] == "PERMISSION_DENIED"
    plugin.agent.execute.assert_awaited_once()


async def test_missing_admin_identity_is_denied_by_default():
    plugin = BrowserPlugin(SimpleNamespace(), {})
    plugin.agent.execute = AsyncMock()
    current = event()
    del current.is_admin
    current.role = "admin"
    result = await plugin.browser_mode(current)
    assert json.loads(result.content[0].text)["error"]["code"] == "PERMISSION_DENIED"
    plugin.agent.execute.assert_not_awaited()


@pytest.mark.parametrize(
    "value", [None, "alice", {}, True, 123, [123], [None], [""], ["  "]]
)
def test_personal_whitelist_rejects_invalid_configuration(value):
    with pytest.raises(BrowserServiceError, match="user_whitelist"):
        BrowserPlugin(SimpleNamespace(), {"browser_use": {"user_whitelist": value}})


async def test_screenshot_is_image_content_and_survives_astrbot_tool_executor():
    from astrbot.api import FunctionTool
    from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor

    provider = SimpleNamespace(provider_config={"modalities": ["text", "image"]})
    context = SimpleNamespace(get_using_provider_async=AsyncMock(return_value=provider))
    plugin = BrowserPlugin(context, {})
    png = b"\x89PNG\r\n\x1a\nimage"
    plugin.agent.execute = AsyncMock(
        return_value=BrowserResult({"success": True}, image=png)
    )
    message_event = event()
    message_event.send = AsyncMock()
    message_event.get_result = Mock(return_value=None)
    tool = FunctionTool(
        name="browser_screenshot",
        description="Screenshot",
        parameters={"type": "object"},
        handler=plugin.browser_screenshot,
    )
    run_context = SimpleNamespace(
        context=SimpleNamespace(event=message_event), tool_call_timeout=30
    )
    outputs = [
        result
        async for result in FunctionToolExecutor._execute_local(tool, run_context)
    ]
    assert len(outputs) == 1
    assert outputs[0].content[1].type == "image"
    assert base64.b64decode(outputs[0].content[1].data) == png
    message_event.send.assert_not_awaited()


@pytest.mark.parametrize("modalities", [None, [], ["text"]])
async def test_screenshot_rejects_unconfigured_or_text_only_provider(modalities):
    context = SimpleNamespace(
        get_using_provider_async=AsyncMock(
            return_value=SimpleNamespace(provider_config={"modalities": modalities})
        )
    )
    plugin = BrowserPlugin(context, {})
    plugin.agent.execute = AsyncMock()
    result = await plugin.browser_screenshot(event())
    assert result.isError
    assert json.loads(result.content[0].text)["error"]["code"] == "VISION_UNAVAILABLE"
    plugin.agent.execute.assert_not_awaited()


def test_all_tools_registered_with_parameter_descriptions():
    from astrbot.core.provider.register import llm_tools

    tools = {
        tool.name: tool
        for tool in llm_tools.func_list
        if tool.name.startswith("browser_")
    }
    assert set(tools) == {
        "browser_mode",
        "browser_open",
        "browser_observe",
        "browser_screenshot",
        "browser_click",
        "browser_hover",
        "browser_drag",
        "browser_fill",
        "browser_press",
        "browser_select",
        "browser_scroll",
        "browser_wait",
        "browser_upload",
        "browser_download",
        "browser_extract",
        "browser_dialog",
        "browser_state",
        "browser_network",
        "browser_intercept",
        "browser_emulate",
        "browser_evaluate",
        "browser_tabs",
        "browser_close",
    }
    assert (
        tools["browser_click"].parameters["properties"]["observation_id"]["type"]
        == "string"
    )
    assert (
        tools["browser_scroll"].parameters["properties"]["pixels"]["type"] == "number"
    )
    assert (
        tools["browser_click"].parameters["properties"]["click_count"]["type"]
        == "number"
    )
    assert tools["browser_drag"].parameters["properties"]["end_y"]["type"] == "number"
    assert tools["browser_upload"].parameters["properties"]["file_ids"]["items"] == {
        "type": "string"
    }


@pytest.mark.parametrize(
    ("name", "arguments", "action"),
    [
        ("browser_click", {"ref": "e1", "button": "right", "click_count": 1}, "click"),
        ("browser_click", {"x": 30, "y": 40, "click_count": 2}, "click"),
        ("browser_hover", {"ref": "e1"}, "hover"),
        ("browser_drag", {"source_ref": "e1", "target_ref": "e2"}, "drag"),
        (
            "browser_drag",
            {"start_x": 10, "start_y": 20, "end_x": 100, "end_y": 200},
            "drag",
        ),
    ],
)
async def test_mouse_tool_parameters_reach_agent(name, arguments, action):
    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"tool_level": "standard"}}
    )
    plugin.agent.execute = AsyncMock(return_value=BrowserResult({"success": True}))
    result = await getattr(plugin, name)(
        event(), observation_id="obs_test", **arguments
    )
    assert not result.isError
    call = plugin.agent.execute.await_args
    assert call.args == (("test:group:one", "alice"), action)
    assert call.kwargs["observation_id"] == "obs_test"
    for key, value in arguments.items():
        assert call.kwargs[key] == value


async def test_screenshot_reaches_next_model_request(tmp_path, monkeypatch):
    from astrbot.api import FunctionTool, ToolSet
    from astrbot.core.agent.hooks import BaseAgentRunHooks
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
    from astrbot.core.agent.tool_image_cache import tool_image_cache
    from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
    from astrbot.core.provider.entities import LLMResponse, ProviderRequest

    monkeypatch.setattr(tool_image_cache, "_cache_dir", str(tmp_path))
    provider = SimpleNamespace(
        provider_config={"id": "test", "modalities": ["text", "image", "tool_use"]}
    )
    provider.text_chat = AsyncMock(
        side_effect=[
            LLMResponse(
                role="assistant",
                completion_text="",
                tools_call_name=["browser_screenshot"],
                tools_call_args=[{}],
                tools_call_ids=["browser-image-test"],
            ),
            LLMResponse(role="assistant", completion_text="已查看截图"),
        ]
    )
    plugin = BrowserPlugin(
        SimpleNamespace(get_using_provider_async=AsyncMock(return_value=provider)), {}
    )
    png = b"\x89PNG\r\n\x1a\nimage"
    plugin.agent.execute = AsyncMock(
        return_value=BrowserResult({"success": True}, image=png)
    )
    message_event = event()
    message_event.send = AsyncMock()
    message_event.get_result = Mock(return_value=None)
    tool = FunctionTool(
        name="browser_screenshot",
        description="Screenshot",
        parameters={"type": "object", "properties": {}},
        handler=plugin.browser_screenshot,
    )
    runner = ToolLoopAgentRunner()
    await runner.reset(
        provider=provider,
        request=ProviderRequest(
            prompt="查看页面", contexts=[], func_tool=ToolSet(tools=[tool])
        ),
        run_context=ContextWrapper(context=SimpleNamespace(event=message_event)),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=BaseAgentRunHooks(),
    )
    async for _ in runner.step_until_done(3):
        pass
    assert provider.text_chat.await_count == 2
    contexts = provider.text_chat.await_args_list[1].kwargs["contexts"]
    encoded = base64.b64encode(png).decode()
    assert encoded in str(contexts)
    assert "image_url" in str(contexts)
    message_event.send.assert_not_awaited()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("batched", [True, False])
async def test_history_compaction_only_after_final_response_and_before_history_save(
    enabled, batched, tmp_path, monkeypatch
):
    from astrbot.api import FunctionTool, ToolSet
    from astrbot.core.agent.hooks import BaseAgentRunHooks
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
    from astrbot.core.agent.tool_image_cache import tool_image_cache
    from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
    from astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal import (
        InternalAgentSubStage,
    )
    from astrbot.core.provider.entities import LLMResponse, ProviderRequest

    monkeypatch.setattr(tool_image_cache, "_cache_dir", str(tmp_path))
    provider = SimpleNamespace(
        provider_config={"id": "test", "modalities": ["text", "image", "tool_use"]}
    )
    responses = (
        [
            LLMResponse(
                role="assistant",
                completion_text="",
                tools_call_name=["browser_screenshot", "browser_screenshot"],
                tools_call_args=[{}, {}],
                tools_call_ids=["history-first", "history-second"],
            )
        ]
        if batched
        else [
            LLMResponse(
                role="assistant",
                completion_text="",
                tools_call_name=["browser_screenshot"],
                tools_call_args=[{}],
                tools_call_ids=["history-first"],
            ),
            LLMResponse(
                role="assistant",
                completion_text="",
                tools_call_name=["browser_screenshot"],
                tools_call_args=[{}],
                tools_call_ids=["history-second"],
            ),
        ]
    )
    provider.text_chat = AsyncMock(
        side_effect=[
            *responses,
            LLMResponse(role="assistant", completion_text="已查看页面"),
        ]
    )
    plugin = BrowserPlugin(
        SimpleNamespace(get_using_provider_async=AsyncMock(return_value=provider)),
        {"browser_use": {"compact_history": enabled}},
    )
    images = [b"first-browser-image", b"second-browser-image"]
    plugin.agent.execute = AsyncMock(
        side_effect=[
            BrowserResult(
                {
                    "success": True,
                    "observation_id": f"obs_{index}",
                    "url": "https://example.com",
                    "title": "测试页面",
                    "frames": [{"text": f"page-{index}-" * 2000}],
                },
                image=png,
            )
            for index, png in enumerate(images)
        ]
    )
    message_event = event()
    message_event.send = AsyncMock()
    message_event.get_result = Mock(return_value=None)

    class HistoryHooks(BaseAgentRunHooks):
        async def on_agent_begin(self, run_context):
            await plugin.prepare_browser_history(message_event, run_context)

        async def on_agent_done(self, run_context, response):
            await plugin.finish_browser_history(message_event, run_context, response)

    tool = FunctionTool(
        name="browser_screenshot",
        description="Screenshot",
        parameters={"type": "object", "properties": {}},
        handler=plugin.browser_screenshot,
    )
    previous_history = [
        *observation_messages("previous-first", "上一轮较早的观察"),
        *observation_messages("previous-latest", "上一轮最后的观察"),
    ]
    previous_history = [message.model_dump() for message in previous_history]
    original_history = deepcopy(previous_history)
    runner = ToolLoopAgentRunner()
    await runner.reset(
        provider=provider,
        request=ProviderRequest(
            prompt="连续观察页面",
            contexts=previous_history,
            func_tool=ToolSet(tools=[tool]),
        ),
        run_context=ContextWrapper(context=SimpleNamespace(event=message_event)),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=HistoryHooks(),
    )
    async for _ in runner.step_until_done(3):
        pass

    first_context = provider.text_chat.await_args_list[1].kwargs["contexts"]
    final_context = provider.text_chat.await_args_list[-1].kwargs["contexts"]
    first_encoded, latest_encoded = [base64.b64encode(png).decode() for png in images]
    assert "page-0-" in str(first_context)
    assert first_encoded in str(first_context)
    assert "page-0-" in str(final_context)
    assert first_encoded in str(final_context)
    assert "page-1-" in str(final_context)
    assert latest_encoded in str(final_context)
    assert [
        (item["role"], item.get("tool_call_id"))
        for item in final_context
        if item["role"] == "tool"
    ] == [
        ("tool", "previous-first"),
        ("tool", "previous-latest"),
        ("tool", "history-first"),
        ("tool", "history-second"),
    ]
    for call in provider.text_chat.await_args_list:
        assert call.kwargs["contexts"][: len(original_history)] == original_history

    # Exercise AstrBot's real save path with a fake database writer.
    runner.req.conversation = SimpleNamespace(cid="browser-test", token_usage=0)
    manager = SimpleNamespace(update_conversation=AsyncMock())
    await InternalAgentSubStage._save_to_history(
        SimpleNamespace(conv_manager=manager),
        message_event,
        runner.req,
        runner.get_final_llm_resp(),
        runner.run_context.messages,
        runner.stats,
    )
    saved = manager.update_conversation.await_args.kwargs["history"]
    assert saved[: len(original_history)] == original_history
    assert previous_history == original_history
    assert ("page-0-" in str(saved)) is (not enabled)
    assert (first_encoded in str(saved)) is (not enabled)
    assert ("page-1-" in str(saved)) is (not enabled)
    assert (latest_encoded in str(saved)) is (not enabled)
    assert plugin._history_boundaries.get() == ()
    message_event.send.assert_not_awaited()


async def test_history_compaction_isolated_between_concurrent_runs():
    from astrbot.core.agent.message import Message
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.provider.entities import LLMResponse

    plugin = BrowserPlugin(SimpleNamespace(), {})
    started = asyncio.Event()
    waiting = 0

    async def execute(owner, action, **arguments):
        if owner[1] == "bob":
            raise AgentBrowserError("TIMEOUT", "页面观察超时")
        return BrowserResult(
            {"success": True, "observation_id": "obs_new", "frames": []}
        )

    plugin.agent.execute = AsyncMock(side_effect=execute)

    async def run(sender):
        nonlocal waiting
        current = event(sender=sender)
        history = observation_messages("previous", f"{sender}的历史页面")
        run_context = ContextWrapper(
            context=SimpleNamespace(event=current),
            messages=[*history, Message(role="user", content="继续浏览")],
        )
        await plugin.prepare_browser_history(current, run_context)
        run_context.messages.extend(
            observation_messages("first", f"{sender}的本轮页面")
        )
        waiting += 1
        if waiting == 2:
            started.set()
        await started.wait()
        result = await plugin.browser_observe(current)
        assert "observation_compacted" not in str(run_context.messages)
        if not result.isError:
            run_context.messages.extend(observation_messages("latest", "最新页面"))
        response = LLMResponse(role="assistant", completion_text="浏览结束")
        run_context.messages.append(Message(role="assistant", content="浏览结束"))
        await plugin.finish_browser_history(current, run_context, response)
        assert run_context.messages[:2] == history
        assert plugin._history_boundaries.get() == ()
        return result, json.loads(run_context.messages[4].content)

    (alice_result, alice_previous), (bob_result, bob_previous) = await asyncio.gather(
        run("alice"),
        run("bob"),
    )
    assert not alice_result.isError
    assert alice_previous["observation_compacted"] is True
    assert bob_result.isError
    assert bob_previous["observation_compacted"] is True
    assert "frames" not in bob_previous
    assert plugin._history_boundaries.get() == ()


@pytest.mark.parametrize("boundary_state", ["kept", "shifted", "removed"])
async def test_completed_run_compacts_only_new_messages_after_boundary(boundary_state):
    from astrbot.core.agent.message import Message
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.provider.entities import LLMResponse

    plugin = BrowserPlugin(SimpleNamespace(), {})
    current = event()
    history = [
        *observation_messages("old-first", "历史页面一"),
        *observation_messages("old-last", "历史页面二"),
    ]
    original = deepcopy(history)
    boundary = Message(role="user", content="本轮请求")
    run_context = ContextWrapper(
        context=SimpleNamespace(), messages=[*history, boundary]
    )
    await plugin.prepare_browser_history(current, run_context)
    assert run_context.messages == [*original, boundary]
    if boundary_state == "shifted":
        run_context.messages = run_context.messages[2:]
    elif boundary_state == "removed":
        run_context.messages = [*history]
    run_context.messages.extend(
        [
            *observation_messages("new-first", "本轮页面一"),
            *observation_messages("new-last", "本轮页面二"),
            Message(role="assistant", content="最终答复"),
        ]
    )
    response = LLMResponse(role="assistant", completion_text="最终答复")
    await plugin.finish_browser_history(current, run_context, response)
    assert history == original
    earlier = json.loads(run_context.messages[-4].content)
    assert earlier.get("observation_compacted", False) is (boundary_state != "removed")
    last = json.loads(run_context.messages[-2].content)
    assert last.get("observation_compacted", False) is (boundary_state != "removed")

    # Reload the completed turn and run again: its serialized prefix stays exact.
    saved = [message.model_dump() for message in run_context.messages]
    reloaded = ContextWrapper(
        context=SimpleNamespace(),
        messages=[
            *[Message.model_validate(message) for message in saved],
            Message(role="user", content="下一轮请求"),
        ],
    )
    await plugin.prepare_browser_history(current, reloaded)
    reloaded.messages.extend(
        [
            *observation_messages("next-first", "下一轮页面一"),
            *observation_messages("next-last", "下一轮页面二"),
            Message(role="assistant", content="下一轮答复"),
        ]
    )
    await plugin.finish_browser_history(current, reloaded, response)
    assert [
        message.model_dump() for message in reloaded.messages[: len(saved)]
    ] == saved
    assert plugin._history_boundaries.get() == ()


@pytest.mark.parametrize(
    "response_kind", ["missing", "tool_call", "error", "untracked"]
)
async def test_history_compaction_skips_without_tracked_final_response(response_kind):
    from astrbot.core.agent.message import Message
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.provider.entities import LLMResponse

    plugin = BrowserPlugin(SimpleNamespace(), {})
    current = event()
    run_context = ContextWrapper(
        context=SimpleNamespace(),
        messages=[
            Message(role="user", content="本轮请求"),
        ],
    )
    if response_kind != "untracked":
        await plugin.prepare_browser_history(current, run_context)
    run_context.messages.extend(
        [
            *observation_messages("first", "页面一"),
            *observation_messages("last", "页面二"),
        ]
    )
    response = None
    if response_kind == "tool_call":
        response = LLMResponse(
            role="assistant", completion_text="", tools_call_name=["browser_observe"]
        )
    elif response_kind == "error":
        response = LLMResponse(role="err", completion_text="执行失败")
    elif response_kind == "untracked":
        response = LLMResponse(role="assistant", completion_text="最终答复")
    original = deepcopy(run_context.messages)
    await plugin.finish_browser_history(current, run_context, response)
    assert run_context.messages == original
    assert plugin._history_boundaries.get() == ()


async def test_screenshot_checks_explicitly_selected_provider():
    provider = SimpleNamespace(
        provider_config={"modalities": ["text", "image", "tool_use"]}
    )
    context = SimpleNamespace(
        get_provider_by_id=Mock(return_value=provider),
        get_using_provider_async=AsyncMock(),
    )
    plugin = BrowserPlugin(context, {})
    plugin.agent.execute = AsyncMock(
        return_value=BrowserResult({"success": True}, image=b"png")
    )
    message_event = event()
    message_event.get_extra = lambda key: "selected-model"
    result = await plugin.browser_screenshot(message_event)
    assert not result.isError
    context.get_provider_by_id.assert_called_once_with("selected-model")
    context.get_using_provider_async.assert_not_awaited()


async def test_upload_imports_direct_chat_attachments_and_deduplicates(tmp_path):
    from astrbot.api.message_components import File, Image

    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"tool_level": "standard"}}
    )
    source = tmp_path / "attachment.txt"
    source.write_bytes(b"attachment")
    picture = tmp_path / "photo.png"
    picture.write_bytes(b"image")
    image = Image.fromFileSystem(str(picture))
    current = event()
    current.get_messages = lambda: [
        File(name="说明.txt", file=str(source)),
        image,
        SimpleNamespace(chain=[File(name="quoted.txt", file=str(source))]),
    ]
    try:
        first = await plugin.browser_upload(current)
        data = json.loads(first.content[0].text)
        assert not first.isError
        assert len(data["files"]) == 2
        assert {f["source"] for f in data["files"]} == {"attachment"}
        assert str(tmp_path) not in first.content[0].text
        again = await plugin.browser_upload(current)
        assert json.loads(again.content[0].text)["files"] == data["files"]
        stranger = event(sender="bob")
        stranger.get_messages = lambda: []
        assert (
            json.loads((await plugin.browser_upload(stranger)).content[0].text)["files"]
            == []
        )
        assert plugin._service._browser is None
    finally:
        paths = [
            f.path
            for f in plugin.agent.storage.files.get(
                (current.unified_msg_origin, "alice"), {}
            ).values()
        ]
        await plugin.terminate()
    assert all(not path.exists() for path in paths)
    assert source.exists() and picture.exists()


async def test_file_send_is_explicit_and_delivery_failure_is_reported(tmp_path):
    from astrbot.api.message_components import File

    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"tool_level": "standard"}}
    )
    source = tmp_path / "attachment.txt"
    source.write_bytes(b"hello")
    current = event()
    current.get_messages = lambda: [File(name="report.txt", file=str(source))]
    current.chain_result = lambda chain: chain
    current.send = AsyncMock()
    try:
        listed = await plugin.browser_upload(current)
        file_id = json.loads(listed.content[0].text)["files"][0]["file_id"]
        current.send.assert_not_awaited()
        sent = await plugin.browser_download(current, operation="send", file_id=file_id)
        assert json.loads(sent.content[0].text)["sent_to_current_chat"]
        outgoing = current.send.call_args.args[0][0]
        assert outgoing.name == "report.txt"
        assert Path(await outgoing.get_file()).read_bytes() == b"hello"
        current.send.side_effect = RuntimeError("platform unavailable")
        failed = await plugin.browser_download(
            current, operation="send", file_id=file_id
        )
        assert failed.isError
        assert json.loads(failed.content[0].text)["error"]["code"] == "FILE_SEND_FAILED"
        assert (
            await plugin.agent.execute(
                (current.unified_msg_origin, "alice"), "download"
            )
        ).data["files"][0]["status"] == "ready"
    finally:
        await plugin.terminate()


async def test_disabled_upload_never_reads_attachments():
    plugin = BrowserPlugin(SimpleNamespace(), {"browser_use": {"enabled": False}})
    current = event()
    current.get_messages = Mock(side_effect=AssertionError("must not read attachments"))
    result = await plugin.browser_upload(current)
    assert json.loads(result.content[0].text)["error"]["code"] == "BROWSER_USE_DISABLED"
    current.get_messages.assert_not_called()


async def test_attachment_error_is_visible_and_does_not_expose_local_paths(tmp_path):
    from astrbot.api.message_components import File

    plugin = BrowserPlugin(
        SimpleNamespace(), {"browser_use": {"tool_level": "standard"}}
    )
    current = event()
    current.get_messages = lambda: [
        File(name="missing.txt", file=str(tmp_path / "missing.txt"))
    ]
    try:
        result = await plugin.browser_upload(current)
        data = json.loads(result.content[0].text)
        assert data["attachment_errors"]
        assert not data["files"]
        assert str(tmp_path) not in result.content[0].text
    finally:
        await plugin.terminate()


@pytest.mark.parametrize(
    ("level", "expected", "count"),
    [
        ("basic", BASE_TOOLS, 13),
        ("standard", STANDARD_TOOLS, 19),
        ("full", FULL_TOOLS, 23),
    ],
)
async def test_tool_levels_expose_exact_definitions_without_changing_other_plugins(
    tool_manager, level, expected, count
):
    from astrbot.api import FunctionTool

    other = FunctionTool(
        name="browser_external",
        description="Other plugin tool",
        parameters={"type": "object", "properties": {}},
        handler_module_path="other_plugin.main",
    )
    tool_manager.func_list.append(other)
    context = SimpleNamespace(get_llm_tool_manager=lambda: tool_manager)
    plugin = BrowserPlugin(context, {"browser_use": {"tool_level": level}})
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()
    try:
        await plugin.initialize()
        names = {tool.name for tool in tool_manager.func_list}
        assert names == expected | {other.name}
        assert len(names) == count + 1
        schemas = tool_manager.get_func_desc_openai_style()
        assert {item["function"]["name"] for item in schemas} == expected | {other.name}
        for name in FULL_TOOLS - expected:
            assert tool_manager.get_func(name) is None
    finally:
        await plugin.terminate()


async def test_enabling_all_advanced_tools_exposes_23_and_preserves_activation(
    tool_manager,
):
    context = SimpleNamespace(get_llm_tool_manager=lambda: tool_manager)
    plugin = BrowserPlugin(context, {"browser_use": {"tool_level": "full"}})
    plugin._service.initialize = AsyncMock()
    plugin._service.close = AsyncMock()
    tool_manager.get_func("browser_evaluate").active = False
    try:
        await plugin.initialize()
        assert len(tool_manager.func_list) == 23
        names = {
            item["function"]["name"]
            for item in tool_manager.get_func_desc_openai_style()
        }
        assert len(names) == 22
        assert "browser_evaluate" not in names
    finally:
        await plugin.terminate()


@pytest.mark.parametrize(
    ("level", "name"),
    [("basic", name) for name in sorted(FULL_TOOLS - BASE_TOOLS)]
    + [("standard", name) for name in sorted(FULL_TOOLS - STANDARD_TOOLS)],
)
async def test_cached_higher_level_calls_fail_before_agent_execution(level, name):
    plugin = BrowserPlugin(SimpleNamespace(), {"browser_use": {"tool_level": level}})
    plugin.agent.execute = AsyncMock()
    result = await plugin._tool(event(), name.removeprefix("browser_"))
    assert result.isError
    error = json.loads(result.content[0].text)["error"]
    assert error["code"] == "TOOL_LEVEL_REQUIRED"
    assert "tool_level" in error["message"]
    plugin.agent.execute.assert_not_awaited()


async def test_basic_upload_never_reads_attachments():
    plugin = BrowserPlugin(SimpleNamespace(), {})
    current = event()
    current.get_messages = Mock(side_effect=AssertionError("must not read attachments"))
    result = await plugin.browser_upload(current)
    assert json.loads(result.content[0].text)["error"]["code"] == "TOOL_LEVEL_REQUIRED"
    current.get_messages.assert_not_called()
    assert not plugin.agent.storage.files


@pytest.mark.parametrize("level", [None, "", "advanced", "Basic", 1, True, [], {}])
def test_tool_level_rejects_unknown_values_and_invalid_types(level):
    with pytest.raises(BrowserServiceError, match="browser_use.tool_level 必须是"):
        BrowserPlugin(SimpleNamespace(), {"browser_use": {"tool_level": level}})


@pytest.mark.parametrize(
    "config_key",
    ["network_enabled", "intercept_enabled", "emulation_enabled", "javascript_enabled"],
)
@pytest.mark.parametrize("value", [False, True])
def test_removed_advanced_switches_fail_fast_even_with_explicit_level(
    config_key, value
):
    with pytest.raises(
        BrowserServiceError, match="未知 BrowserUse 配置.*" + config_key
    ):
        BrowserPlugin(
            SimpleNamespace(),
            {"browser_use": {"tool_level": "full", config_key: value}},
        )
