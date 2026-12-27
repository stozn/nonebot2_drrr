"""NoneBot message types used by the Drrr adapter."""

from __future__ import annotations

from collections.abc import Iterable

from nonebot.adapters import Message as BaseMessage
from nonebot.adapters import MessageSegment as BaseMessageSegment


class MessageSegment(BaseMessageSegment["Message"]):
    """A text, URL, or user mention segment."""

    @classmethod
    def get_message_class(cls) -> type[Message]:
        return Message

    @classmethod
    def text(cls, text: str) -> MessageSegment:
        return cls("text", {"text": text})

    @classmethod
    def url(cls, url: str) -> MessageSegment:
        return cls("url", {"url": url})

    @classmethod
    def mention(cls, user_id: str, name: str = "") -> MessageSegment:
        return cls("mention", {"user_id": str(user_id), "name": name})

    @classmethod
    def at(cls, user_id: str, name: str = "") -> MessageSegment:
        return cls.mention(user_id, name)

    def __str__(self) -> str:
        if self.type == "text":
            return str(self.data.get("text", ""))
        if self.type == "url":
            return str(self.data.get("url", ""))
        if self.type == "mention":
            return "@" + str(self.data.get("name") or self.data.get("user_id", ""))
        return ""

    def is_text(self) -> bool:
        return self.type == "text"


class Message(BaseMessage[MessageSegment]):
    """Drrr message collection with safe plain-text construction."""

    @classmethod
    def get_segment_class(cls) -> type[MessageSegment]:
        return MessageSegment

    @staticmethod
    def _construct(msg: str) -> Iterable[MessageSegment]:
        if msg:
            yield MessageSegment.text(msg)
