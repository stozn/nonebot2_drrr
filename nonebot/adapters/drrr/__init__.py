"""Drrr.com adapter for NoneBot2."""

from .adapter import Adapter
from .bot import Bot
from .event import DrrrEvent, DrrrMessageEvent, DrrrSocketEvent
from .message import Message, MessageSegment

__all__ = [
    "Adapter",
    "Bot",
    "DrrrEvent",
    "DrrrMessageEvent",
    "DrrrSocketEvent",
    "Message",
    "MessageSegment",
]
