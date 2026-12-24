"""Drrr events normalized for NoneBot2."""

from __future__ import annotations

from typing import Any

from nonebot.adapters import Event as BaseEvent
from nonebot.utils import escape_tag
from pydantic import ConfigDict

from models import Message, MessageType

from .message import Message as DrrrMessage


class DrrrEvent(BaseEvent):
    """Common event fields and the abstract NoneBot event contract."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    event_type: str
    event_name: str
    description: str = ""
    user_id: str = ""
    session_id: str = ""
    message_text: str = ""
    is_at_me: bool = False
    raw: Any = None
    raw_message: Any = None

    def get_type(self) -> str:
        return self.event_type

    def get_event_name(self) -> str:
        return self.event_name

    def get_event_description(self) -> str:
        detail = self.description or repr(self.raw_message or self.raw or {})
        return escape_tag(detail)

    def get_message(self) -> DrrrMessage:
        if self.raw_message is None:
            raise ValueError("Event has no message!")
        return DrrrMessage(self.message_text)

    def get_user_id(self) -> str:
        if not self.user_id:
            raise ValueError("Event has no user context!")
        return self.user_id

    def get_session_id(self) -> str:
        if not self.session_id:
            raise ValueError("Event has no session context!")
        return self.session_id

    def is_tome(self) -> bool:
        return self.is_at_me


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


class DrrrMessageEvent(DrrrEvent):
    """A normalized Drrr room message or room notice."""

    room_id: str

    @classmethod
    def from_message(
        cls,
        message: Message,
        *,
        room_id: str,
        bot_id: str = "",
        bot_name: str = "",
    ) -> "DrrrMessageEvent":
        sender = message.sender
        user_id = str(sender.id) if sender and sender.id else ""
        message_type = message.type
        event_name = getattr(message, "raw_type", "") or getattr(
            message_type, "value", str(message_type)
        )
        direct = message.type in (MessageType.DM, MessageType.DM_URL)
        if message.type in _MESSAGE_TYPES:
            event_type = "message"
        elif message.type in _NOTICE_TYPES:
            event_type = "notice"
        else:
            event_type = "meta_event"

        session_id = f"drrr:dm:{user_id}" if direct else f"drrr:room:{room_id}:{user_id}"
        mentions = {str(uid) for uid in message.mentions}
        at_me = bool(bot_id and bot_id in mentions)
        if bot_name and message.content.startswith(f"@{bot_name}"):
            at_me = True
        return cls(
            event_type=event_type,
            event_name=event_name,
            description=f"{sender.name}: {message.content}" if sender else message.content,
            user_id=user_id,
            session_id=session_id,
            message_text=message.content,
            is_at_me=at_me,
            raw=getattr(message, "payload", None),
            raw_message=message,
            room_id=room_id,
        )


class DrrrSocketEvent(DrrrEvent):
    """A raw Socket.IO event not represented by a room talk."""

    socket_name: str
    room_id: str = ""

    @classmethod
    def from_socket(
        cls, name: str, payload: Any, *, room_id: str = ""
    ) -> "DrrrSocketEvent":
        return cls(
            event_type="meta_event",
            event_name=name,
            description=f"{name}: {repr(payload)[:240]}",
            raw=payload,
            socket_name=name,
            room_id=room_id,
            session_id=f"drrr:room:{room_id}" if room_id else "drrr:socket",
        )
