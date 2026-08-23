"""Recall Bot messages from OneBot group chats."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from typing import Any

from aiocqhttp.exceptions import ActionFailed
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.message_components import Reply
from astrbot.api.star import Context, Star


CacheKey = tuple[str, str, str]

UNAUTHORIZED_MESSAGE = "你无权执行撤回操作，请联系群主或群管理员处理。"
NOT_BOT_MESSAGE = "只能撤回 Bot 发送的消息。"
NO_RECALLABLE_MESSAGE = "未找到当前群可撤回的 Bot 消息。"
HISTORY_UNAVAILABLE_MESSAGE = (
    "无法获取 Bot 最新消息，请检查 OneBot 协议端是否支持群历史接口。"
)
DELETE_FAILED_MESSAGE = "撤回失败，请确认消息仍在可撤回时限内。"


class RecallPlugin(Star):
    """Allow trusted group users to recall Bot messages with ``撤回``."""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        """Initialize runtime-only caches for group message IDs.

        Args:
            context: AstrBot plugin context.
            config: Plugin configuration supplied by AstrBot.
        """
        super().__init__(context)
        self.config = config
        self._latest_message_ids: dict[CacheKey, int] = {}
        self._group_locks: dict[CacheKey, asyncio.Lock] = {}

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.regex(r"^撤回$")
    async def recall(
        self,
        event: AstrMessageEvent,
    ) -> AsyncGenerator[MessageEventResult, None]:
        """Recall a replied-to Bot message or the latest Bot group message.

        Args:
            event: The matching group-message event.

        Yields:
            A user-facing error result when the recall cannot proceed.
        """
        try:
            if not await self._is_authorized(event):
                yield event.plain_result(UNAUTHORIZED_MESSAGE)
                return

            reply = self._reply(event)
            if reply is not None:
                target_id = self._positive_int(reply.id)
                if target_id is None or str(reply.sender_id) != str(
                    event.get_self_id()
                ):
                    yield event.plain_result(NOT_BOT_MESSAGE)
                    return
                feedback = await self._recall_target(event, target_id)
            else:
                feedback = await self._recall_latest_message(event)

            if feedback is not None:
                yield event.plain_result(feedback)
        finally:
            event.stop_event()

    @filter.after_message_sent()
    async def cache_latest_message(self, event: AstrMessageEvent) -> None:
        """Refresh the runtime cache after AstrBot sends a group message.

        Args:
            event: The event whose response AstrBot has just sent.
        """
        if event.get_platform_name() != "aiocqhttp" or not event.get_group_id():
            return

        key = self._cache_key(event)
        async with self._group_lock(key):
            try:
                message_id = await self._fetch_latest_bot_message_id(event)
            except Exception:
                logger.warning(
                    "Unable to refresh latest Bot message cache for group %s.",
                    event.get_group_id(),
                    exc_info=True,
                )
                return

            if message_id is not None:
                self._latest_message_ids[key] = message_id

    async def _is_authorized(self, event: AstrMessageEvent) -> bool:
        """Return whether the sender may recall messages in this group.

        AstrBot administrators, configured whitelist entries, and current QQ
        group owners or administrators are accepted. Invalid identities and API
        failures are rejected to avoid granting access on uncertain state.

        Args:
            event: The incoming recall event.

        Returns:
            Whether the sender has recall permission.
        """
        group_id = self._positive_int(event.get_group_id())
        sender_id = self._positive_int(event.get_sender_id())
        self_id = self._positive_int(event.get_self_id())
        if group_id is None or sender_id is None or self_id is None:
            logger.warning("Rejecting recall request with invalid OneBot IDs.")
            return False

        if event.is_admin():
            return True

        sender_id_text = str(event.get_sender_id()).strip()
        if sender_id_text in self._whitelist_ids():
            return True

        try:
            member = await event.bot.call_action(
                "get_group_member_info",
                group_id=group_id,
                user_id=sender_id,
                no_cache=True,
                self_id=self_id,
            )
        except Exception:
            logger.warning(
                "Unable to check QQ group role for recall request.",
                exc_info=True,
            )
            return False

        if not isinstance(member, Mapping):
            logger.warning("QQ group role response is not a mapping.")
            return False

        role = member.get("role")
        if role == "owner" or role == "admin":
            return True
        if role != "member":
            logger.warning("QQ group role response lacks a valid role.")
        return False

    async def _recall_target(
        self,
        event: AstrMessageEvent,
        target_id: int,
    ) -> str | None:
        """Recall one explicit Bot message while holding its group lock.

        Args:
            event: The recall event.
            target_id: The positive OneBot message ID to delete.

        Returns:
            An error message, or ``None`` after a successful silent recall.
        """
        key = self._cache_key(event)
        async with self._group_lock(key):
            return await self._delete_message(event, key, target_id)

    async def _recall_latest_message(self, event: AstrMessageEvent) -> str | None:
        """Find and recall the latest Bot message for the current group.

        A fresh history lookup wins over the cache. The cache is only used when
        the lookup fails or no longer includes a known Bot message.

        Args:
            event: The recall event.

        Returns:
            An error message, or ``None`` after a successful silent recall.
        """
        key = self._cache_key(event)
        async with self._group_lock(key):
            try:
                target_id = await self._fetch_latest_bot_message_id(event)
            except Exception:
                logger.warning(
                    "Unable to load group history before direct recall.",
                    exc_info=True,
                )
                target_id = self._latest_message_ids.get(key)
                if target_id is None:
                    return HISTORY_UNAVAILABLE_MESSAGE
            else:
                if target_id is not None:
                    self._latest_message_ids[key] = target_id
                else:
                    target_id = self._latest_message_ids.get(key)
                    if target_id is None:
                        return NO_RECALLABLE_MESSAGE

            return await self._delete_message(event, key, target_id)

    async def _delete_message(
        self,
        event: AstrMessageEvent,
        key: CacheKey,
        target_id: int,
    ) -> str | None:
        """Delete a message and remove its matching cache entry on success.

        This method requires the caller to hold the lock returned by
        ``_group_lock(key)``.

        Args:
            event: The recall event.
            key: Cache namespace for the group and Bot instance.
            target_id: The positive OneBot message ID to delete.

        Returns:
            An error message, or ``None`` when the deletion succeeds.
        """
        self_id = self._positive_int(event.get_self_id())
        if self_id is None:
            logger.warning("Cannot delete a message with an invalid Bot ID.")
            return DELETE_FAILED_MESSAGE

        try:
            await event.bot.call_action(
                "delete_msg",
                message_id=target_id,
                self_id=self_id,
            )
        except Exception:
            logger.warning("OneBot delete_msg failed.", exc_info=True)
            return DELETE_FAILED_MESSAGE

        if self._latest_message_ids.get(key) == target_id:
            del self._latest_message_ids[key]
        return None

    async def _fetch_latest_bot_message_id(
        self,
        event: AstrMessageEvent,
    ) -> int | None:
        """Fetch the newest valid Bot message ID from supported group history.

        NapCat accepts ``message_seq`` and Lagrange.OneBot accepts
        ``message_id``. Lagrange is tried only when NapCat rejects its argument
        shape with an OneBot ``ActionFailed`` response.

        Args:
            event: A group event associated with the target OneBot client.

        Returns:
            The latest valid Bot message ID, if present in the recent history.

        Raises:
            ValueError: The event identity or history response is malformed.
            Exception: The OneBot history action cannot be completed.
        """
        group_id = self._positive_int(event.get_group_id())
        self_id = self._positive_int(event.get_self_id())
        if group_id is None or self_id is None:
            raise ValueError("OneBot group or Bot ID is invalid.")

        try:
            response = await event.bot.call_action(
                "get_group_msg_history",
                group_id=group_id,
                message_seq=0,
                count=100,
                reverse_order=False,
                self_id=self_id,
            )
        except ActionFailed:
            response = await event.bot.call_action(
                "get_group_msg_history",
                group_id=group_id,
                message_id=0,
                count=100,
                self_id=self_id,
            )

        return self._latest_bot_message_id_from_response(response, self_id)

    @staticmethod
    def _latest_bot_message_id_from_response(
        response: Any,
        self_id: int,
    ) -> int | None:
        """Extract the last valid Bot-authored message from one history result.

        Args:
            response: Raw OneBot group-history response.
            self_id: Numeric Bot QQ ID.

        Returns:
            The newest valid Bot message ID, or ``None`` when absent.

        Raises:
            ValueError: The response lacks the required messages list.
        """
        if not isinstance(response, Mapping):
            raise ValueError("Group history response is not a mapping.")

        messages = response.get("messages")
        if not isinstance(messages, list):
            raise ValueError("Group history response lacks a messages list.")

        for message in reversed(messages):
            if not isinstance(message, Mapping):
                continue
            message_id = RecallPlugin._positive_int(message.get("message_id"))
            if message_id is None:
                continue
            if str(message.get("user_id")) == str(self_id):
                return message_id
        return None

    def _whitelist_ids(self) -> set[str]:
        """Return valid configured whitelist identifiers as stripped strings."""
        values = self.config.get("whitelist_ids", [])
        if not isinstance(values, list):
            return set()

        normalized_ids: set[str] = set()
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                continue
            normalized = str(value).strip()
            if normalized:
                normalized_ids.add(normalized)
        return normalized_ids

    @staticmethod
    def _cache_key(event: AstrMessageEvent) -> CacheKey:
        """Build an isolated cache namespace for one platform, Bot, and group."""
        return (
            str(event.get_platform_id()),
            str(event.get_self_id()),
            str(event.get_group_id()),
        )

    def _group_lock(self, key: CacheKey) -> asyncio.Lock:
        """Return the lock serializing cache and recall actions for one group."""
        lock = self._group_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._group_locks[key] = lock
        return lock

    @staticmethod
    def _positive_int(value: object) -> int | None:
        """Convert an identifier to a positive integer without accepting booleans."""
        if isinstance(value, bool):
            return None
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    @staticmethod
    def _reply(event: AstrMessageEvent) -> Reply | None:
        """Return the first reply component in an incoming message chain."""
        return next(
            (
                component
                for component in event.get_messages()
                if isinstance(component, Reply)
            ),
            None,
        )
