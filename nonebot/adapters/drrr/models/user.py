"""用户模型。"""

from __future__ import annotations

from dataclasses import dataclass, replace

NO_TRIPCODE = "无"


def as_flag(value) -> bool:
    """兼容服务器 JSON 布尔值和旧表单的字符串表示。"""
    return value is True or value == 1 or value in ("1", "true")


@dataclass(slots=True)
class User:
    """房间内的用户。

    Attributes:
        id: 服务器下发的唯一用户 ID。
        name: 用户名。
        icon: 头像名称。
        tc: Tripcode（未设置时为空字符串，展示为"无"）。
        device: 设备标识（web/mobile 等）。
        is_admin: 是否为 drrr 全局管理员（与房间管理权限无关）。
    """

    id: str
    name: str
    icon: str = ""
    tc: str = NO_TRIPCODE
    device: str = ""
    is_admin: bool = False
    player: bool = False
    alive: bool = False

    @classmethod
    def from_json(cls, data: dict, known: User | None = None) -> User:
        uid = str(data["id"]) if data.get("id") is not None else ""
        user = replace(known) if known and uid == known.id else cls(uid, "")
        for key in ("name", "icon", "device"):
            if key in data:
                setattr(user, key, data[key] or "")
        if "tripcode" in data:
            user.tc = data["tripcode"] or NO_TRIPCODE
        elif known and user.name != known.name:
            # 不能把旧昵称对应的管理员身份沿用到另一个身份。
            user.tc = NO_TRIPCODE
        for key in ("admin", "player", "alive"):
            if key in data:
                setattr(user, "is_admin" if key == "admin" else key, as_flag(data[key]))
        return user

    def __str__(self) -> str:
        return f"@{self.name}[{self.tc}]"


@dataclass(slots=True)
class BannedUser:
    """被拉黑（ban）的用户。

    服务器下发的 ban 目标可能是完整用户对象，也可能只有 id；
    因此 ``name/tc/icon`` 允许为空。
    """

    id: str
    name: str = ""
    tc: str = ""
    icon: str = ""

    @classmethod
    def from_user(cls, user: User) -> BannedUser:
        return cls(id=user.id, name=user.name, tc=user.tc, icon=user.icon)


class UserRegistry(dict[str, User]):
    """房间用户表：``id -> User``，提供便捷查询。"""

    __slots__ = ()

    def find_by_name(self, name: str, *, tc: str | None = None) -> User | None:
        for user in self.values():
            if user.name == name and (not tc or user.tc == tc):
                return user
        return None

    def find_by_tc(self, tc: str) -> User | None:
        for user in self.values():
            if user.tc == tc:
                return user
        return None
