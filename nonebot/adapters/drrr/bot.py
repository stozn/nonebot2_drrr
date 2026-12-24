"""Drrr Bot facade and message sending API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from nonebot.adapters import Bot as BaseBot
from nonebot.message import handle_event

from .event import DrrrEvent, DrrrMessageEvent
from .message import Message, MessageSegment

if TYPE_CHECKING:
    from .adapter import Adapter


class Bot(BaseBot):
    """NoneBot Bot facade backed by the existing Drrr client."""

    def __init__(self, adapter: "Adapter", self_id: str):
        super().__init__(adapter, self_id)
        self.adapter: Adapter = adapter

    @property
    def client(self):
        if self.adapter.client is None:
            raise RuntimeError("Drrr client has not started")
        return self.adapter.client

    @property
    def room(self):
        return self.client.room

    @property
    def own_user(self):
        return self.client.own_user

    @property
    def admins(self) -> list[str]:
        return self.client.admins

    async def handle_event(self, event: DrrrEvent) -> None:
        """Dispatch a normalized Drrr event through NoneBot matchers."""
        await handle_event(self, event)

    async def send(
        self,
        event: DrrrEvent,
        message: str | Message | MessageSegment,
        **kwargs: Any,
    ) -> Any:
        """Send a public reply, a direct reply, or a URL message."""
        text, url = self._message_parts(message)
        if not text and not url:
            return None

        direct_to = kwargs.get("to")
        if direct_to is None and isinstance(event, DrrrMessageEvent):
            raw = event.raw_message
            if getattr(raw, "type", None) in ("dm", "dm_url") or getattr(
                getattr(raw, "type", None), "value", None
            ) in ("dm", "dm_url"):
                sender = getattr(raw, "sender", None)
                direct_to = getattr(sender, "id", None)

        if kwargs.get("private") and direct_to is None:
            try:
                direct_to = event.get_user_id()
            except ValueError:
                direct_to = None

        if direct_to is not None:
            if url:
                return await self.call_api(
                    "send_dm_url", to=str(direct_to), message=text, url=url
                )
            return await self.call_api(
                "send_dm", to=str(direct_to), message=text
            )

        if url:
            return await self.call_api("send_url", message=text, url=url)
        return await self.call_api(
            "send_message", message=text, plain=bool(kwargs.get("plain", False))
        )

    @staticmethod
    def _message_parts(
        message: str | Message | MessageSegment,
    ) -> tuple[str, str | None]:
        if isinstance(message, str):
            return message, None
        if isinstance(message, MessageSegment):
            segments = [message]
        elif isinstance(message, Message):
            segments = list(message)
        else:
            raise TypeError(f"Unsupported Drrr message: {type(message)!r}")

        text: list[str] = []
        urls: list[str] = []
        for segment in segments:
            if segment.type == "url":
                value = str(segment.data.get("url", ""))
                if value:
                    urls.append(value)
            elif segment.type == "mention":
                name = segment.data.get("name") or segment.data.get("user_id", "")
                text.append("@" + str(name))
            else:
                text.append(str(segment))
        if len(urls) > 1:
            text.extend(urls)
            return "".join(text), None
        return "".join(text), urls[0] if urls else None

    async def send_message(self, message: str, *, plain: bool = False) -> Any:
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
        return await self.call_api(
            "send_dm_url", to=user_id, message=message, url=url
        )

    async def music(self, name: str, url: str) -> Any:
        return await self.call_api("music", name=name, url=url)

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
        return await self.call_api(
            "set_game_state", receiver=user_id, key=key, enabled=enabled
        )

    async def set_game_default(self, key: str, enabled: bool) -> Any:
        return await self.call_api("set_game_default", key=key, enabled=enabled)

    async def room_limit(self, limit: int) -> Any:
        return await self.call_api("room_limit", limit=limit)

    async def toggle_dj_mode(self, enabled: bool = True) -> Any:
        return await self.call_api("toggle_dj_mode", enabled=enabled)

    async def toggle_music_full_mode(self, enabled: bool = True) -> Any:
        return await self.call_api("toggle_music_full_mode", enabled=enabled)

    async def hide_earlier_messages(self, *, confirmed: bool = False) -> Any:
        return await self.call_api(
            "hide_earlier_messages", confirmed=confirmed
        )

    def find_user(self, *, name: str | None = None, tc: str | None = None) -> str | None:
        return self.client.find_user(name=name, tc=tc)

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.call_api("get", path=path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.call_api("post", path=path, **kwargs)

    async def post_legacy(
        self, data: dict[str, Any], *, loudness: int | None = None
    ) -> Any:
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
