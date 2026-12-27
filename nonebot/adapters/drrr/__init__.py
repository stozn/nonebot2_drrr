"""Drrr adapter for NoneBot2."""

from .adapter import Adapter
from .bot import Bot
from .config import AdapterConfig, BotConfig
from .event import (
    DrrrEvent,
    DrrrMessageEvent,
    DrrrMetaEvent,
    DrrrNoticeEvent,
    DrrrSocketEvent,
    PrivateMessageEvent,
    RoomMessageEvent,
)
from .message import Message, MessageSegment
from .models import MessageType, Room, User

Event = DrrrEvent
MessageEvent = DrrrMessageEvent
NoticeEvent = DrrrNoticeEvent
MetaEvent = DrrrMetaEvent

__all__ = [
    "Adapter",
    "AdapterConfig",
    "Bot",
    "BotConfig",
    "DrrrEvent",
    "DrrrMessageEvent",
    "DrrrMetaEvent",
    "DrrrNoticeEvent",
    "DrrrSocketEvent",
    "Event",
    "Message",
    "MessageEvent",
    "MessageSegment",
    "MessageType",
    "MetaEvent",
    "NoticeEvent",
    "PrivateMessageEvent",
    "Room",
    "RoomMessageEvent",
    "User",
]
