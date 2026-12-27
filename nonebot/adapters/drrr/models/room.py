"""房间模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .user import User, UserRegistry, as_flag


@dataclass(slots=True)
class Room:
    """当前所在的房间。

    Attributes:
        name: 房间名。
        description: 房间描述。
        limit: 人数上限。
        users: 房间用户表（``id -> User``）。
        language: 房间语言。
        room_id: 房间 ID。
        music: 是否允许点歌。
        dj_mode: 是否开启 DJ 模式。
        music_full_mode: 试听歌曲是否按完整时长排队。
        music_np: 当前播放的歌曲信息（now playing）。
        host_id: 房主用户 ID。
        update: 服务器房间状态版本号（供轮询更新使用）。
        banned_ids: 被拉黑用户 ID 集合。
    """

    theme: str = "description"
    game_defaults: dict = field(default_factory=dict)
    name: str = ""
    description: str = ""
    limit: int = 0
    users: UserRegistry = field(default_factory=UserRegistry)
    language: str = ""
    room_id: str = ""
    music: bool = False
    dj_mode: bool = False
    music_full_mode: bool = False
    music_np: dict | bool = False
    host_id: str = ""
    update: int = 0
    banned_ids: set[str] = field(default_factory=set)
    game_room: bool = False
    hidden_room: bool = False
    knock_limited: bool = False
    history_since: float = 0.0
    replay_count: int = 0
    policy: dict = field(default_factory=dict)
    playlist: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return (
            f"【{self.name}】{self.room_id} | {self.description} | {len(self.users)}/{self.limit}"
        )

    def is_host(self, user_id: str) -> bool:
        return bool(user_id) and str(user_id) == self.host_id

    def update_from_json(self, data: dict[str, Any]) -> bool:
        """从 /json.php?fast=1 的响应体更新房间状态。

        Args:
            data: json.php 返回的字典（含 roomId/users/name 等字段）。

        Returns:
            是否成功（响应中确实包含房间信息）。
        """
        if not data.get("roomId"):
            return False
        return self.apply_profile(data)

    def apply_profile(self, data: dict[str, Any]) -> bool:
        """合并房间快照或增量。省略 users 与明确传入空列表含义不同。"""
        rid = str(data.get("roomId") or self.room_id)
        if self.room_id and self.room_id != rid:
            return False
        self.room_id = rid
        for key in ("theme", "name", "description", "language", "update"):
            if key in data:
                setattr(self, key, data[key])
        if "limit" in data and str(data["limit"]).isdecimal():
            self.limit = int(data["limit"])
        if isinstance(data.get("history_since"), (int, float)):
            self.history_since = max(self.history_since, data["history_since"])
        if isinstance(data.get("replay_count"), int):
            self.replay_count = data["replay_count"]
        if "host" in data:
            host = data["host"]
            if isinstance(host, dict):
                host = host.get("id")
            self.host_id = str(host) if host is not None else ""
        for attr, keys in (
            ("music", ("musicRoom", "music")),
            ("dj_mode", ("djMode", "music_dj_mode", "dj_mode")),
            ("music_full_mode", ("musicFullMode", "music_full_mode")),
            ("game_room", ("gameRoom",)),
            ("hidden_room", ("hiddenRoom",)),
            ("knock_limited", ("knockLimited", "knock_limit")),
        ):
            for key in keys:
                if key in data:
                    setattr(self, attr, as_flag(data[key]))
                    break
        if isinstance(data.get("playlist"), dict):
            self.playlist = dict(data["playlist"])
        if "np" in data:
            self.music_np = data["np"] if isinstance(data["np"], dict) else False
        if isinstance(data.get("policy"), dict):
            self.policy = dict(data["policy"])
        if isinstance(data.get("users"), list):
            self.apply_user_changes({"all": data["users"]})
        return True

    def apply_user_changes(self, changes: dict) -> bool:
        """应用 user-profile。遇到资料不足的未知成员时请求调用方刷新快照。"""
        complete = True
        for op in ("+", "-", "set", "all"):
            if op not in changes:
                continue
            entries = changes[op]
            if not isinstance(entries, list):
                entries = [entries]
            updated = UserRegistry() if op == "all" else self.users
            valid = True
            for raw in entries:
                uid = raw.get("id") if isinstance(raw, dict) else raw
                if not isinstance(uid, (str, int)) or not str(uid):
                    valid = False
                    continue
                uid = str(uid)
                if op == "-":
                    updated.pop(uid, None)
                    continue
                if not isinstance(raw, dict) or (uid not in self.users and not raw.get("name")):
                    valid = False
                    continue
                updated[uid] = User.from_json(raw, self.users.get(uid))
            if valid and op == "all":
                self.users = updated
            complete &= valid
        return complete
