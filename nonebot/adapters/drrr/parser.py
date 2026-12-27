"""消息解析器：把 Socket.IO/JSON 原始数据转换为类型化模型。"""

from __future__ import annotations

import logging
import math
from typing import Any

from .models import (
    AsyncResponse,
    BanMessage,
    DirectMessage,
    DirectURLMessage,
    ErrorMessage,
    JoinMessage,
    KickMessage,
    LeaveMessage,
    MeMessage,
    Message,
    MessageType,
    MusicMessage,
    NewDescMessage,
    NewHostMessage,
    RoomProfileMessage,
    SystemMessage,
    UnbanMessage,
    UnknownMessage,
    URLMessage,
    UserProfileMessage,
)
from .models.message import RoomEvent
from .models.room import Room
from .models.user import User, as_flag


def _ids(value) -> tuple[str, ...]:
    if isinstance(value, str):
        value = value.split(",")
    elif not isinstance(value, (list, tuple)):
        value = [value]
    return tuple(
        str(uid)
        for uid in value
        if isinstance(uid, (int, str)) and not isinstance(uid, bool) and str(uid)
    )


class Parser:
    """将 talk JSON 对象转换为类型化消息模型。"""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger(__name__)

    # ------------------------------------------------------------------
    # 用户解析
    # ------------------------------------------------------------------
    def _resolve_user(self, room: Room, uid: Any, *, placeholder=False) -> User | None:
        if isinstance(uid, dict):
            return User.from_json(uid, room.users.get(str(uid.get("id"))))
        if not isinstance(uid, (str, int)) or uid == "" or isinstance(uid, bool):
            return None
        return room.users.get(str(uid)) or (User(str(uid), "") if placeholder else None)

    # ------------------------------------------------------------------
    # 消息解析
    # ------------------------------------------------------------------
    def talk_to_message(self, data: dict[str, Any], room: Room) -> Message | None:
        """解析单个 talk 对象；未知服务端类型保留为 UnknownMessage。"""
        msg = self._parse_talk(data, room)
        if msg is not None:
            msg.raw = dict(data)
        if msg and msg.type in (
            MessageType.MESSAGE,
            MessageType.ME,
            MessageType.DM,
            MessageType.DM_URL,
            MessageType.URL,
            MessageType.JOIN,
        ):
            msg.is_me = as_flag(data.get("is_me"))
            msg.mentions = _ids(data.get("mention"))
            if str(data.get("loudness")).isdecimal():
                msg.loudness = int(data["loudness"])
        return msg

    def _parse_talk(self, data: dict, room: Room) -> Message | None:
        msg_type = data.get("type")
        msg_id = data.get("id")
        msg_time = float(data.get("time") or 0.0)
        if not math.isfinite(msg_time):
            return None
        sender = self._resolve_user(room, data.get("from"), placeholder=True)

        # 兜底：from 不在房间用户表时以独立用户对象重建（join 等消息自带完整用户）
        behavior = {"join": JoinMessage, "leave": LeaveMessage, "new-host": NewHostMessage}
        if msg_type in behavior:
            user = self._resolve_user(room, data.get("user"), placeholder=True) or sender
            return behavior[msg_type](id=msg_id, time=msg_time, sender=user)

        if msg_type in (
            "playlist",
            "playlist-add",
            "knock",
            "roll",
            "player",
            "alive",
            "game_default",
            "censor",
        ):
            target = data.get("to")
            key = data.get("key", "") if msg_type == "game_default" else msg_type
            return RoomEvent(
                id=msg_id,
                time=msg_time,
                type=MessageType(msg_type),
                sender=sender,
                to=self._resolve_user(room, target, placeholder=True),
                playlist=data.get("playlist") or {},
                music=data.get("music") or {},
                key=key,
                value=data.get("value") if msg_type == "game_default" else data.get(key),
                user_ids=_ids(data.get("user_ids")),
                content=data.get("message") or "",
            )

        if msg_type in ("message", "dm", "url", "dm_url", "me"):
            content = str(data.get("message") or "")
            if msg_type == "me":
                content = str(data.get("content") or content)
            url = data.get("url")
            to_data = data.get("to")
            receiver = self._resolve_user(room, to_data, placeholder=True)
            private = bool(receiver or as_flag(data.get("secret")) or msg_type in ("dm", "dm_url"))
            if url and private:
                return DirectURLMessage(
                    id=msg_id,
                    time=msg_time,
                    sender=sender,
                    content=content,
                    to=receiver,
                    receiver=receiver,
                    url=url,
                )
            if url:
                return URLMessage(id=msg_id, time=msg_time, sender=sender, content=content, url=url)
            if private:
                return DirectMessage(
                    id=msg_id,
                    time=msg_time,
                    sender=sender,
                    content=content,
                    to=receiver,
                    receiver=receiver,
                )
            cls = MeMessage if msg_type == "me" else Message
            return cls(id=msg_id, time=msg_time, sender=sender, content=content)

        if msg_type == MessageType.MUSIC.value:
            music = data.get("music") or {}
            return MusicMessage(
                id=msg_id,
                time=msg_time,
                sender=sender,
                name=music.get("name", ""),
                play_url=music.get("playURL", ""),
                share_url=music.get("shareURL", ""),
                thumbnail_url=music.get("thumbnailURL", ""),
                music=dict(music),
                content=f"分享了 {music.get('name', '')}",
            )

        moderation = {"kick": KickMessage, "ban": BanMessage, "unban": UnbanMessage}
        if msg_type in moderation:
            target = self._resolve_target(data.get("to"), room)
            return moderation[msg_type](
                id=msg_id,
                time=msg_time,
                content=data.get("message", ""),
                sender=sender,
                target=target,
                to=target,
            )

        if msg_type == MessageType.SYSTEM.value:
            return SystemMessage(
                id=msg_id,
                time=msg_time,
                content=data.get("message", ""),
                reason=data.get("reason", ""),
            )

        if msg_type == MessageType.ROOM_PROFILE.value:
            return RoomProfileMessage(
                id=msg_id,
                time=msg_time,
                sender=sender,
                profile=data.get("profile") or {},
            )

        if msg_type == MessageType.NEW_DESCRIPTION.value:
            return NewDescMessage(
                id=msg_id,
                time=msg_time,
                sender=sender,
                description=data.get("description", ""),
            )

        if msg_type == MessageType.ASYNC_RESPONSE.value:
            to_data = data.get("to")
            return AsyncResponse(
                id=msg_id,
                time=msg_time,
                sender=sender,
                secret=data.get("secret", ""),
                content=data.get("message", ""),
                title=data.get("title", ""),
                level=data.get("level", ""),
                to=self._resolve_user(room, to_data, placeholder=True),
                stop_fetching=bool(data.get("stop-fetching")),
            )

        if msg_type == MessageType.USER_PROFILE.value:
            changes = {op: data[op] for op in ("+", "-", "set", "all") if op in data}
            return UserProfileMessage(id=msg_id, time=msg_time, sender=sender, changes=changes)

        if msg_type == "error":
            return ErrorMessage(
                id=msg_id,
                time=msg_time,
                content=data.get("error", ""),
                reload=bool(data.get("reload", False)),
            )

        self.logger.debug("未知消息类型: %s", msg_type)
        return UnknownMessage(
            id=msg_id,
            time=msg_time,
            sender=sender,
            content=str(data.get("message") or data.get("content") or ""),
            raw_type=str(msg_type or "unknown"),
            payload=dict(data),
        )

    def _resolve_target(self, to_data: Any, room: Room) -> User | str | None:
        """解析踢人/封禁的目标：优先返回房间内用户对象，否则返回 id。"""
        if not isinstance(to_data, dict):
            return str(to_data) if to_data is not None else None
        uid = str(to_data.get("id", ""))
        user = room.users.get(uid)
        if user is not None:
            return user
        # 服务器可能返回不完整的 banned 用户信息
        if "tripcode" in to_data or "name" in to_data:
            return User.from_json(to_data)
        return uid

    def talks_to_messages(self, talks: list[dict[str, Any]], room: Room) -> list[Message]:
        """解析 talks 数组。"""
        result: list[Message] = []
        for talk in talks:
            try:
                msg = self.talk_to_message(talk, room)
            except Exception:
                self.logger.exception("消息解析失败")
                msg = None
            if msg is not None:
                result.append(msg)
        return result
