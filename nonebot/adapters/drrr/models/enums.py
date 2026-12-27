"""类型枚举：房间消息与通知。"""

from __future__ import annotations

from enum import Enum


class MessageType(str, Enum):
    """入站消息类型，对应 Socket.IO/JSON 中的 ``type`` 字段。

    使用 ``str`` 值以兼容服务器返回的字符串（如 ``"message"``），
    dm、url 和 dm_url 根据消息属性派生。
    """

    # ---- 服务器 type 字段 ----
    JOIN = "join"
    LEAVE = "leave"
    MESSAGE = "message"
    MUSIC = "music"
    ME = "me"
    NEW_HOST = "new-host"
    ASYNC_RESPONSE = "async-response"
    KICK = "kick"
    BAN = "ban"
    UNBAN = "unban"
    SYSTEM = "system"
    ROOM_PROFILE = "room-profile"
    NEW_DESCRIPTION = "new-description"
    USER_PROFILE = "user-profile"

    # ---- 本地派生类型（服务器不会直接下发） ----
    DM = "dm"
    URL = "url"
    DM_URL = "dm_url"

    # ---- 错误、未知事件与其他房间通知 ----
    ERROR = "error"
    UNKNOWN = "unknown"
    PLAYLIST = "playlist"
    PLAYLIST_ADD = "playlist-add"
    KNOCK = "knock"
    ROLL = "roll"
    PLAYER = "player"
    ALIVE = "alive"
    GAME_DEFAULT = "game_default"
    CENSOR = "censor"
