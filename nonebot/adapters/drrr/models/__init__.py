"""数据模型包：dataclass + enum 完整封装消息与实体。"""

from .enums import MessageType
from .message import (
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
    MusicMessage,
    NewDescMessage,
    NewHostMessage,
    RoomEvent,
    RoomProfileMessage,
    SystemMessage,
    UnbanMessage,
    UnknownMessage,
    URLMessage,
    UserProfileMessage,
)
from .room import Room
from .user import BannedUser, User

__all__ = [
    # enums
    "MessageType",
    # message
    "AsyncResponse",
    "BanMessage",
    "DirectMessage",
    "DirectURLMessage",
    "ErrorMessage",
    "JoinMessage",
    "KickMessage",
    "LeaveMessage",
    "MeMessage",
    "Message",
    "MusicMessage",
    "NewDescMessage",
    "NewHostMessage",
    "RoomEvent",
    "RoomProfileMessage",
    "UserProfileMessage",
    "SystemMessage",
    "UnbanMessage",
    "UnknownMessage",
    "URLMessage",
    # room / user
    "Room",
    "BannedUser",
    "User",
]
