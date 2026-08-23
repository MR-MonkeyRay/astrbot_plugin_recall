"""Behavioral tests for the AstrBot OneBot recall plugin."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest
from aiocqhttp.exceptions import ActionFailed
from astrbot.api.event import MessageEventResult
from astrbot.api.message_components import Reply
from astrbot.core.pipeline.context_utils import call_handler
from astrbot.core.pipeline.respond import stage as respond_stage_module
from astrbot.core.pipeline.respond.stage import RespondStage

import main

from main import (
    DELETE_FAILED_MESSAGE,
    HISTORY_UNAVAILABLE_MESSAGE,
    NO_RECALLABLE_MESSAGE,
    NOT_BOT_MESSAGE,
    UNAUTHORIZED_MESSAGE,
    RecallPlugin,
)


_MISSING = object()


class FakeBot:
    """Minimal OneBot client with scripted action responses."""

    def __init__(self, responses: dict[str, object]) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses = responses

    async def call_action(self, action: str, **kwargs: Any) -> Any:
        """Record an action and return its scripted result."""
        params = dict(kwargs)
        self.calls.append((action, params))
        response = self.responses.get(action, _MISSING)
        if response is _MISSING:
            raise AssertionError(f"Unexpected OneBot action: {action}")
        if isinstance(response, list):
            if not response:
                raise AssertionError(f"No scripted response left for {action}")
            response = response.pop(0)
        if callable(response):
            response = response(action, params)
        if inspect.isawaitable(response):
            response = await response
        if isinstance(response, BaseException):
            raise response
        return response


class FakeEvent:
    """Small event double supporting the plugin and response-stage contracts."""

    def __init__(
        self,
        bot: FakeBot,
        *,
        is_admin: bool = False,
        messages: list[object] | None = None,
        platform_name: str = "aiocqhttp",
        platform_id: str = "adapter-a",
        self_id: str = "9001",
        group_id: str = "100",
        sender_id: str = "200",
    ) -> None:
        self.bot = bot
        self._is_admin = is_admin
        self._messages = messages or []
        self._platform_name = platform_name
        self._platform_id = platform_id
        self._self_id = self_id
        self._group_id = group_id
        self._sender_id = sender_id
        self._result: MessageEventResult | None = None
        self._extras: dict[str, object] = {}
        self.sent_texts: list[str] = []
        self.stopped = False

    def get_platform_name(self) -> str:
        """Return the adapter type."""
        return self._platform_name

    def get_platform_id(self) -> str:
        """Return the configured adapter instance ID."""
        return self._platform_id

    def get_self_id(self) -> str:
        """Return the Bot QQ ID."""
        return self._self_id

    def get_group_id(self) -> str:
        """Return the current group QQ ID."""
        return self._group_id

    def get_sender_id(self) -> str:
        """Return the sender QQ ID."""
        return self._sender_id

    def get_sender_name(self) -> str:
        """Return a stable name required by RespondStage logging."""
        return "tester"

    def get_messages(self) -> list[object]:
        """Return the inbound message chain."""
        return self._messages

    def is_admin(self) -> bool:
        """Return whether AstrBot marked this sender as an administrator."""
        return self._is_admin

    def plain_result(self, text: str) -> MessageEventResult:
        """Build a real AstrBot result for call_handler."""
        return MessageEventResult().message(text)

    def set_result(self, result: MessageEventResult) -> None:
        """Store a pipeline result."""
        self._result = result

    def get_result(self) -> MessageEventResult | None:
        """Return the current pipeline result."""
        return self._result

    def clear_result(self) -> None:
        """Clear a response-stage result."""
        self._result = None

    def get_extra(self, key: str, default: object = None) -> object:
        """Return a temporary event property."""
        return self._extras.get(key, default)

    def set_extra(self, key: str, value: object) -> None:
        """Set a temporary event property."""
        self._extras[key] = value

    def _outline_chain(self, _: object) -> str:
        """Provide the logging helper used by RespondStage."""
        return ""

    async def send(self, chain: object) -> None:
        """Capture plain text delivered by RespondStage."""
        components = getattr(chain, "chain", [])
        self.sent_texts.append(
            "".join(str(getattr(component, "text", "")) for component in components),
        )

    def stop_event(self) -> None:
        """Record that no later handler or LLM should receive this event."""
        self.stopped = True

    def is_stopped(self) -> bool:
        """Expose the scheduler-facing stop flag."""
        return self.stopped


def make_plugin(config: dict[str, object] | None = None) -> RecallPlugin:
    """Build a plugin without needing a running AstrBot instance."""
    return RecallPlugin(None, config or {})


def history(*messages: dict[str, object]) -> dict[str, object]:
    """Build a OneBot group-history response."""
    return {"messages": list(messages)}


def action_names(bot: FakeBot) -> list[str]:
    """Return action names in call order."""
    return [action for action, _ in bot.calls]


def result_text(result: MessageEventResult) -> str:
    """Return a plain result's text for precise user-facing assertions."""
    return result.get_plain_text()


async def assert_feedback(
    plugin: RecallPlugin,
    event: FakeEvent,
    expected: str,
) -> None:
    """Assert an error yields before stop_event and outside the group lock."""
    handler = plugin.recall(event)
    result = await anext(handler)
    assert result_text(result) == expected
    assert not plugin._group_lock(plugin._cache_key(event)).locked()
    assert not event.stopped
    with pytest.raises(StopAsyncIteration):
        await anext(handler)
    assert event.stopped


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_admin", "whitelist_ids"),
    [(True, []), (False, [" 200 "]), (False, [200])],
    ids=["astrbot-admin", "string-whitelist", "integer-whitelist"],
)
async def test_astrbot_admin_and_whitelist_authorize_without_role_lookup(
    is_admin: bool,
    whitelist_ids: list[object],
) -> None:
    """Trusted local identities need no QQ role request."""
    bot = FakeBot({})
    plugin = make_plugin({"whitelist_ids": whitelist_ids})
    event = FakeEvent(bot, is_admin=is_admin)

    assert await plugin._is_authorized(event)
    assert bot.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "admin"])
async def test_current_group_owner_and_admin_are_authorized(role: str) -> None:
    """QQ role data grants permission only for owner and admin."""
    bot = FakeBot({"get_group_member_info": {"role": role}})
    plugin = make_plugin()
    event = FakeEvent(bot)

    assert await plugin._is_authorized(event)
    assert bot.calls == [
        (
            "get_group_member_info",
            {"group_id": 100, "user_id": 200, "no_cache": True, "self_id": 9001},
        ),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("responses", "event_kwargs"),
    [
        ({"get_group_member_info": {"role": "member"}}, {}),
        ({"get_group_member_info": {}}, {}),
        (
            {"get_group_member_info": ActionFailed({"retcode": 100})},
            {},
        ),
        ({}, {"sender_id": "not-a-qq-id"}),
    ],
    ids=["member", "missing-role", "role-api-failure", "invalid-id"],
)
async def test_recall_rejects_untrusted_or_invalid_senders(
    responses: dict[str, object],
    event_kwargs: dict[str, str],
) -> None:
    """Every failed authorization yields the same denial without deletion."""
    bot = FakeBot(responses)
    plugin = make_plugin()
    event = FakeEvent(bot, **event_kwargs)

    await assert_feedback(plugin, event, UNAUTHORIZED_MESSAGE)
    assert "delete_msg" not in action_names(bot)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role",
    [None, "guest", []],
    ids=["missing", "unknown", "unhashable"],
)
async def test_malformed_group_role_logs_and_rejects(
    monkeypatch: pytest.MonkeyPatch,
    role: object,
) -> None:
    """Malformed QQ group roles fail closed and leave an audit warning."""
    warnings: list[str] = []

    class WarningLogger:
        def warning(self, message: str, *_: object, **__: object) -> None:
            warnings.append(message)

    monkeypatch.setattr(main, "logger", WarningLogger())
    bot = FakeBot({"get_group_member_info": {"role": role}})
    plugin = make_plugin()
    event = FakeEvent(bot)

    assert not await plugin._is_authorized(event)
    assert warnings == ["QQ group role response lacks a valid role."]


@pytest.mark.asyncio
async def test_authorized_bot_reply_deletes_exact_message_silently() -> None:
    """An authorized reply to a Bot message deletes its quoted ID once."""
    bot = FakeBot({"delete_msg": None})
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot, messages=[Reply(id="123", sender_id="9001")])

    results = [result async for result in plugin.recall(event)]

    assert results == []
    assert event.stopped
    assert bot.calls == [
        ("delete_msg", {"message_id": 123, "self_id": 9001}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        Reply(id="123", sender_id="9002"),
        Reply(id="123", sender_id=None),
        Reply(id="not-a-message-id", sender_id="9001"),
    ],
    ids=["other-sender", "missing-sender", "invalid-message-id"],
)
async def test_reply_requires_a_valid_bot_message(reply: Reply) -> None:
    """Quoted non-Bot or malformed messages are never deleted."""
    bot = FakeBot({})
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot, messages=[reply])

    await assert_feedback(plugin, event, NOT_BOT_MESSAGE)
    assert bot.calls == []


@pytest.mark.asyncio
async def test_reply_delete_failure_returns_precise_feedback() -> None:
    """OneBot deletion failures are surfaced after the group lock is released."""
    bot = FakeBot({"delete_msg": ActionFailed({"retcode": 1200})})
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot, messages=[Reply(id="123", sender_id="9001")])

    await assert_feedback(plugin, event, DELETE_FAILED_MESSAGE)
    assert action_names(bot) == ["delete_msg"]


@pytest.mark.asyncio
async def test_direct_recall_uses_newest_bot_message_from_napcat_history() -> None:
    """NapCat history is scanned from the returned tail toward the newest Bot ID."""
    bot = FakeBot(
        {
            "get_group_msg_history": history(
                {"message_id": 1, "user_id": "300"},
                {"message_id": 11, "user_id": "9001"},
                {"message_id": 12, "user_id": "300"},
                {"message_id": 13, "user_id": 9001},
            ),
            "delete_msg": None,
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)

    results = [result async for result in plugin.recall(event)]

    assert results == []
    assert event.stopped
    assert bot.calls == [
        (
            "get_group_msg_history",
            {
                "group_id": 100,
                "message_seq": 0,
                "count": 100,
                "reverse_order": False,
                "self_id": 9001,
            },
        ),
        ("delete_msg", {"message_id": 13, "self_id": 9001}),
    ]


@pytest.mark.asyncio
async def test_direct_recall_retries_lagrange_only_after_napcat_action_failed() -> None:
    """The Lagrange parameter shape is a compatibility retry, not a default."""
    bot = FakeBot(
        {
            "get_group_msg_history": [
                ActionFailed({"retcode": 1404}),
                history({"message_id": 88, "user_id": "9001"}),
            ],
            "delete_msg": None,
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)

    results = [result async for result in plugin.recall(event)]

    assert results == []
    assert bot.calls[0][1]["message_seq"] == 0
    assert bot.calls[1] == (
        "get_group_msg_history",
        {"group_id": 100, "message_id": 0, "count": 100, "self_id": 9001},
    )
    assert bot.calls[2] == ("delete_msg", {"message_id": 88, "self_id": 9001})


@pytest.mark.asyncio
async def test_direct_recall_refreshes_before_using_and_clearing_cache() -> None:
    """A fresh history result beats an older cache entry and is cleared on success."""
    bot = FakeBot(
        {
            "get_group_msg_history": history(
                {"message_id": 99, "user_id": "9001"},
            ),
            "delete_msg": None,
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)
    key = plugin._cache_key(event)
    plugin._latest_message_ids[key] = 42

    results = [result async for result in plugin.recall(event)]

    assert results == []
    assert bot.calls[-1] == ("delete_msg", {"message_id": 99, "self_id": 9001})
    assert key not in plugin._latest_message_ids


@pytest.mark.asyncio
async def test_direct_recall_uses_cache_when_history_errors() -> None:
    """A failed history request falls back to the in-process message cache."""
    bot = FakeBot(
        {
            "get_group_msg_history": RuntimeError("history unavailable"),
            "delete_msg": None,
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)
    key = plugin._cache_key(event)
    plugin._latest_message_ids[key] = 42

    results = [result async for result in plugin.recall(event)]

    assert results == []
    assert action_names(bot) == ["get_group_msg_history", "delete_msg"]
    assert bot.calls[-1] == ("delete_msg", {"message_id": 42, "self_id": 9001})
    assert key not in plugin._latest_message_ids


@pytest.mark.asyncio
async def test_direct_recall_reports_when_history_and_cache_are_unavailable() -> None:
    """No history support and no runtime cache yields the protocol guidance."""
    bot = FakeBot(
        {
            "get_group_msg_history": [
                ActionFailed({"retcode": 1404}),
                ActionFailed({"retcode": 1404}),
            ],
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)

    await assert_feedback(plugin, event, HISTORY_UNAVAILABLE_MESSAGE)
    assert action_names(bot) == ["get_group_msg_history", "get_group_msg_history"]


@pytest.mark.asyncio
async def test_direct_recall_reports_when_history_has_no_bot_message() -> None:
    """A successful history lookup without a Bot message does not delete users' messages."""
    bot = FakeBot(
        {
            "get_group_msg_history": history(
                {"message_id": 10, "user_id": "300"},
            ),
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)

    await assert_feedback(plugin, event, NO_RECALLABLE_MESSAGE)
    assert action_names(bot) == ["get_group_msg_history"]


@pytest.mark.asyncio
async def test_cache_keys_isolate_platform_bot_and_group() -> None:
    """Caches with different platform, Bot, or group identities never overlap."""
    bot = FakeBot(
        {
            "get_group_msg_history": [
                history({"message_id": 10, "user_id": "9001"}),
                history({"message_id": 20, "user_id": "9001"}),
                history({"message_id": 30, "user_id": "9002"}),
                history({"message_id": 40, "user_id": "9001"}),
            ],
        },
    )
    plugin = make_plugin()
    events = [
        FakeEvent(bot),
        FakeEvent(bot, platform_id="adapter-b"),
        FakeEvent(bot, self_id="9002"),
        FakeEvent(bot, group_id="101"),
    ]

    for event in events:
        await plugin.cache_latest_message(event)

    assert {
        plugin._cache_key(event): expected
        for event, expected in zip(events, [10, 20, 30, 40], strict=True)
    } == plugin._latest_message_ids


@pytest.mark.asyncio
async def test_same_group_cache_refreshes_are_serialized() -> None:
    """Concurrent refreshes retain the newer second response for one group key."""
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    async def scripted_history(_: str, __: dict[str, Any]) -> dict[str, object]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return history({"message_id": 10, "user_id": "9001"})
        return history({"message_id": 20, "user_id": "9001"})

    bot = FakeBot({"get_group_msg_history": scripted_history})
    plugin = make_plugin()
    event = FakeEvent(bot)

    first = asyncio.create_task(plugin.cache_latest_message(event))
    await first_started.wait()
    second = asyncio.create_task(plugin.cache_latest_message(event))
    await asyncio.sleep(0)
    assert call_count == 1

    release_first.set()
    await asyncio.gather(first, second)

    assert plugin._latest_message_ids[plugin._cache_key(event)] == 20


@pytest.mark.asyncio
async def test_cache_hook_ignores_non_onebot_and_non_group_events() -> None:
    """Post-send cache refreshes never query history outside target group events."""
    bot = FakeBot({})
    plugin = make_plugin()

    await plugin.cache_latest_message(FakeEvent(bot, platform_name="discord"))
    await plugin.cache_latest_message(FakeEvent(bot, group_id=""))

    assert bot.calls == []


@pytest.mark.asyncio
async def test_feedback_reaches_response_stage_without_holding_group_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real scheduler path sends feedback, runs the hook, then stops safely."""
    bot = FakeBot(
        {
            "get_group_msg_history": [
                RuntimeError("initial history unavailable"),
                history({"message_id": 77, "user_id": "9001"}),
            ],
        },
    )
    plugin = make_plugin({"whitelist_ids": ["200"]})
    event = FakeEvent(bot)
    stage = RespondStage()
    stage.enable_seg = False
    stage.platform_settings = {}
    hook_events: list[FakeEvent] = []

    async def run_cache_hook(hook_event: FakeEvent, _: object) -> bool:
        hook_events.append(hook_event)
        await plugin.cache_latest_message(hook_event)
        return False

    monkeypatch.setattr(respond_stage_module, "call_event_hook", run_cache_hook)

    async def dispatch() -> None:
        async for _ in call_handler(event, plugin.recall):
            await stage.process(event)

    await asyncio.wait_for(dispatch(), timeout=1)

    assert event.sent_texts == [HISTORY_UNAVAILABLE_MESSAGE]
    assert hook_events == [event]
    assert plugin._latest_message_ids[plugin._cache_key(event)] == 77
    assert event.stopped
