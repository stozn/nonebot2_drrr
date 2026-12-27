"""Translate Drrr talks into the NoneBot event model."""

from __future__ import annotations

import re
from typing import Any

from nonebot.exception import NoLogException
from nonebot.utils import escape_tag
from pydantic import ConfigDict, Field

from nonebot.adapters import Event as BaseEvent

from .message import Message, MessageSegment
from .models import DirectURLMessage, MessageType, Room, URLMessage, User
from .models import Message as Talk

_MESSAGE_TYPES = {
    MessageType.MESSAGE,
    MessageType.ME,
    MessageType.DM,
    MessageType.URL,
    MessageType.DM_URL,
}
_NOTICE_TYPES = {
    MessageType.JOIN,
    MessageType.LEAVE,
    MessageType.MUSIC,
    MessageType.NEW_HOST,
    MessageType.KICK,
    MessageType.BAN,
    MessageType.UNBAN,
    MessageType.ROOM_PROFILE,
    MessageType.USER_PROFILE,
    MessageType.NEW_DESCRIPTION,
    MessageType.PLAYLIST,
    MessageType.PLAYLIST_ADD,
    MessageType.KNOCK,
    MessageType.ROLL,
    MessageType.PLAYER,
    MessageType.ALIVE,
    MessageType.GAME_DEFAULT,
    MessageType.CENSOR,
}


_DIRECT = {MessageType.DM, MessageType.DM_URL}


def _segments(talk: Talk, room: Room | None, bot_id: str, bot_name: str) -> Message:
    text = talk.content or ""
    message = Message()
    for uid in talk.mentions:
        user = room.users.get(uid) if room else None
        name = user.name if user else bot_name if uid == bot_id else ""
        if name:
            match = re.search(r"@" + re.escape(name) + r"(?=\s|$|[，,:：。!！])", text)
            if match:
                message += text[: match.start()]
                text = text[match.end() :]
        message.append(MessageSegment.mention(uid, name))
    if text:
        message += text
    if isinstance(talk, (URLMessage, DirectURLMessage)) and talk.url:
        message.append(MessageSegment.url(talk.url))
    return message


def _for_matcher(original: Message, bot_id: str, bot_name: str) -> tuple[Message, bool]:
    """A leading address is metadata for on_command, never part of the command."""
    message = original.copy()
    addressed = False
    if message and message[0].type == "mention" and bot_id and message[0].data["user_id"] == bot_id:
        message.pop(0)
        addressed = True
    if message and message[0].is_text():
        text = str(message[0])
        if not addressed and bot_name:
            prefix = re.match(r"^\s*@" + re.escape(bot_name) + r"(?=$|[\s，,:：。!！])", text)
            if prefix:
                text = text[prefix.end() :]
                addressed = True
        if addressed:
            text = text.lstrip(" \t\r\n，,:：。!！")
            if text:
                message[0] = MessageSegment.text(text)
            else:
                message.pop(0)
    # NoneBot's command trie looks at the first segment even for an empty message.
    if not message:
        message.append(MessageSegment.text(""))
    return message, addressed


class DrrrEvent(BaseEvent):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    event_type: str
    event_name: str
    room_id: str
    self_id: str = ""
    user_id: str = ""
    session_id: str
    is_at_me: bool = False
    raw: Any = Field(default=None, repr=False)
    raw_message: Talk | None = Field(default=None, repr=False)

    def get_type(self) -> str:
        return self.event_type

    def get_event_name(self) -> str:
        return self.event_name

    def get_event_description(self) -> str:
        return escape_tag(f"{self.event_name} in {self.room_id} from {self.user_id or 'server'}")

    def get_message(self) -> Message:
        raise ValueError("This event has no chat message")

    def get_user_id(self) -> str:
        if not self.user_id:
            raise ValueError("This event has no user")
        return self.user_id

    def get_session_id(self) -> str:
        return self.session_id

    def is_tome(self) -> bool:
        return self.is_at_me

    @property
    def sender(self) -> User | None:
        return self.raw_message.sender if self.raw_message else None

    @classmethod
    def from_message(
        cls,
        message: Talk,
        *,
        room_id: str,
        bot_id: str = "",
        bot_name: str = "",
        room: Room | None = None,
    ) -> DrrrEvent:
        uid = str(message.sender.id) if message.sender and message.sender.id else ""
        kind = message.type
        name = getattr(message, "raw_type", "") or getattr(kind, "value", str(kind))
        direct = kind in _DIRECT
        session = f"drrr:dm:{uid}" if direct else f"drrr:room:{room_id}:{uid}"
        if bot_name:
            session = f"drrr:{bot_name}:{session[5:]}"
        fields: dict[str, Any] = dict(
            room_id=room_id,
            self_id=bot_name,
            user_id=uid,
            session_id=session,
            raw_message=message,
            event_name=name,
            raw=message.raw or getattr(message, "payload", None),
        )
        if kind in _MESSAGE_TYPES:
            original = _segments(message, room, bot_id, bot_name)
            normalized, addressed = _for_matcher(original, bot_id, bot_name)
            addressed = addressed or bool(bot_id and bot_id in message.mentions)
            event = PrivateMessageEvent if direct else RoomMessageEvent
            return event(
                **fields,
                event_type="message",
                is_at_me=direct or addressed,
                message=normalized,
                original_message=original,
                message_text=message.content or "",
                message_id=str(message.id) if message.id is not None else "",
                is_private=direct,
                loudness=message.loudness,
            )
        if kind in _NOTICE_TYPES:
            return DrrrNoticeEvent(**fields, event_type="notice")
        return DrrrMetaEvent(**fields, event_type="meta_event")


class DrrrMessageEvent(DrrrEvent):
    message: Message = Field(repr=False)
    original_message: Message = Field(repr=False)
    message_text: str = Field(repr=False)
    message_id: str
    is_private: bool
    loudness: int | None = None

    def get_message(self) -> Message:
        return self.message


class RoomMessageEvent(DrrrMessageEvent):
    """Room chat, URL or /me action."""


class PrivateMessageEvent(DrrrMessageEvent):
    """A direct message with optional URL."""


class DrrrNoticeEvent(DrrrEvent):
    """Room and member changes, music and other room notifications."""


class DrrrMetaEvent(DrrrEvent):
    """System messages and unknown talk types."""


class DrrrSocketEvent(DrrrMetaEvent):
    socket_name: str

    def get_log_string(self) -> str:
        raise NoLogException("Drrr")

    @classmethod
    def from_socket(
        cls, name: str, payload: Any, *, room_id: str = "", self_id: str = ""
    ) -> DrrrSocketEvent:
        return cls(
            event_type="meta_event",
            event_name=name,
            raw=payload,
            socket_name=name,
            room_id=room_id,
            self_id=self_id,
            session_id=f"drrr:{self_id}:socket:{room_id}",
        )
