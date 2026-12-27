"""Drrr Bot facade and message sending API."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from nonebot.log import logger
from nonebot.message import handle_event

from nonebot.adapters import Bot as BaseBot
from nonebot.adapters import Event as BaseEvent
from nonebot.adapters import Message as BaseMessage
from nonebot.adapters import MessageSegment as BaseSegment

from .client import BotClient
from .event import DrrrEvent, DrrrMessageEvent
from .message import Message, MessageSegment
from .models import Room, User

if TYPE_CHECKING:
    from .adapter import Adapter


class Bot(BaseBot):
    """One account and its currently connected Drrr room."""

    def __init__(self, adapter: Adapter, client: BotClient):
        super().__init__(adapter, client.name)
        self.client = client
        self._events: set[asyncio.Task[None]] = set()

    def _publish(self, event: DrrrEvent) -> None:
        # Matchers can wait for a subsequent event. Never await them while
        # holding the room state lock or processing a socket acknowledgement.
        task = asyncio.create_task(self.handle_event(event), name=f"drrr:{self.self_id}:event")
        self._events.add(task)
        task.add_done_callback(self._event_done)

    def _event_done(self, task: asyncio.Task[None]) -> None:
        self._events.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            logger.opt(exception=exc).error("Drrr event delivery failed for {}", self.self_id)

    async def _close_events(self, *, graceful: bool) -> None:
        pending = self._events.copy()
        if graceful and pending:
            _, pending = await asyncio.wait(pending, timeout=2)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def room(self) -> Room:
        return self.client.room

    @property
    def own_user(self) -> User | None:
        return self.client.own_user

    async def handle_event(self, event: DrrrEvent) -> None:
        await handle_event(self, event)

    async def send(
        self,
        event: BaseEvent,
        message: str | BaseMessage | BaseSegment,
        **kwargs: Any,
    ) -> Any:
        """Reply in the original conversation. Never fall back from a DM to public."""
        if not isinstance(event, DrrrEvent):
            raise TypeError("Expected a Drrr event")
        if event.self_id and event.self_id != self.self_id:
            raise ValueError("Event belongs to another bot")
        if event.room_id != self.client.room_id:
            raise ValueError("Event belongs to another room")
        direct = isinstance(event, DrrrMessageEvent) and event.is_private
        to = kwargs.get("to")
        private = kwargs.get("private", False)
        if not isinstance(private, bool):
            raise TypeError("private must be boolean")
        if to is None and (direct or private):
            to = event.get_user_id()
        if to is not None and (type(to) not in (int, str) or not str(to).strip()):
            raise ValueError("Missing private recipient")
        text, url, mention = self._message_parts(message)
        if not text and not url:
            return None
        fields = {"message": text}
        if url:
            fields["url"] = url
        if to is not None:
            return await self.call_api("send_dm_url" if url else "send_dm", to=str(to), **fields)
        if mention:
            fields["mention"] = mention
        if not url:
            return await self.call_api("send_message", plain=kwargs.get("plain", True), **fields)
        return await self.call_api("send_url", **fields)

    def _message_parts(
        self,
        message: str | BaseMessage | BaseSegment,
    ) -> tuple[str, str | None, str | None]:
        if isinstance(message, str):
            return message, None, None
        if not isinstance(message, (MessageSegment, Message)):
            raise TypeError("Expected a Drrr message or string")
        segments = [message] if isinstance(message, MessageSegment) else message
        text: list[str] = []
        url = mention = None
        for part in segments:
            if part.type == "url":
                if url is not None:
                    raise ValueError("Drrr accepts one URL attachment per message")
                url = part.data["url"]
                if not url:
                    raise ValueError("Empty URL attachment")
            elif part.type == "mention":
                uid = part.data["user_id"]
                user = self.room.users.get(uid)
                name = user.name if user else part.data.get("name") or uid
                if not text and user:
                    mention = uid
                text.append(f"@{name} ")
            elif part.type == "text":
                text.append(str(part))
            else:
                raise ValueError(f"Unsupported message segment {part.type!r}")
        return "".join(text), url, mention

    async def send_message(self, message: str, *, plain: bool = True) -> Any:
        return await self.call_api("send_message", message=message, plain=plain)

    async def whisper(self, message: str) -> Any:
        return await self.call_api("whisper", message=message)

    async def mention(self, user_id: str, message: str) -> Any:
        return await self.call_api("mention", to=user_id, message=message)

    async def me(self, message: str) -> Any:
        return await self.call_api("me", message=message)

    async def send_direct_message(self, user_id: str, message: str) -> Any:
        return await self.call_api("send_dm", to=user_id, message=message)

    async def send_url(self, message: str, url: str) -> Any:
        return await self.call_api("send_url", message=message, url=url)

    async def send_direct_url(self, user_id: str, message: str, url: str) -> Any:
        return await self.call_api("send_dm_url", to=user_id, message=message, url=url)

    async def music(self, name: str, url: str, *, add_to_playlist: str | None = None) -> Any:
        return await self.call_api("music", name=name, url=url, add_to_playlist=add_to_playlist)

    async def chown(self, user_id: str) -> Any:
        return await self.call_api("chown", receiver=user_id)

    async def kick(self, user_id: str) -> Any:
        return await self.call_api("kick", receiver=user_id)

    async def ban(self, user_id: str) -> Any:
        return await self.call_api("ban", receiver=user_id)

    async def unban(self, user_id: str) -> Any:
        return await self.call_api("unban", receiver=user_id)

    async def leave_room(self) -> Any:
        return await self.call_api("leave_room")

    async def title(self, name: str) -> Any:
        return await self.call_api("title", name=name)

    async def description(self, description: str) -> Any:
        return await self.call_api("description", description=description)

    async def music_skip(self) -> Any:
        return await self.call_api("music_skip")

    async def room_theme(self, theme: str) -> Any:
        return await self.call_api("room_theme", theme=theme)

    async def toggle_knock_limit(self, enabled: bool) -> Any:
        return await self.call_api("toggle_knock_limit", enabled=enabled)

    async def set_game_state(self, user_id: str, key: str, enabled: bool) -> Any:
        return await self.call_api("set_game_state", receiver=user_id, key=key, enabled=enabled)

    async def set_game_default(self, key: str, enabled: bool) -> Any:
        return await self.call_api("set_game_default", key=key, enabled=enabled)

    async def room_limit(self, limit: int) -> Any:
        return await self.call_api("room_limit", limit=limit)

    async def toggle_dj_mode(self, enabled: bool = True) -> Any:
        return await self.call_api("toggle_dj_mode", enabled=enabled)

    async def toggle_music_full_mode(self, enabled: bool = True) -> Any:
        return await self.call_api("toggle_music_full_mode", enabled=enabled)

    async def hide_earlier_messages(self, *, confirmed: bool = False) -> Any:
        return await self.call_api("hide_earlier_messages", confirmed=confirmed)

    def find_user(self, *, name: str | None = None, tc: str | None = None) -> str | None:
        return self.client.find_user(name=name, tc=tc)

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.call_api("get", path=path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.call_api("post", path=path, **kwargs)

    async def post_legacy(self, data: dict[str, Any], *, loudness: int | None = None) -> Any:
        return await self.call_api("post_legacy", data=data, loudness=loudness)

    async def get_lounge_legacy(self, *, timeout: float = 5) -> Any:
        return await self.call_api("get_lounge_legacy", timeout=timeout)

    async def get_talks_legacy(self, url: str, *, timeout: float = 4) -> Any:
        return await self.call_api("get_talks_legacy", url=url, timeout=timeout)

    async def share_apple_music(
        self,
        item_id: str,
        media_type: str,
        store: str,
        *,
        add_to_playlist: str | None = None,
    ) -> Any:
        return await self.call_api(
            "share_apple_music",
            item_id=item_id,
            type=media_type,
            store=store,
            add_to_playlist=add_to_playlist,
        )

    async def start_netease_login(self) -> Any:
        return await self.call_api("start_netease_login")

    async def netease_song_url(
        self, song_id: str, level: str = "standard", *, timeout: float = 10
    ) -> Any:
        return await self.call_api(
            "netease_song_url", song_id=song_id, level=level, timeout=timeout
        )

    async def emit_socket(self, event: str, data: Any = None) -> Any:
        return await self.call_api("socket_emit", event=event, data=data)

    async def request_socket(
        self,
        event: str,
        data: Any,
        response_events: set[str] | tuple[str, ...] | list[str],
        *,
        timeout: float = 10,
        response_match: dict[str, Any] | None = None,
    ) -> Any:
        return await self.call_api(
            "socket_request",
            event=event,
            data=data,
            response_events=response_events,
            timeout=timeout,
            response_match=response_match,
        )
