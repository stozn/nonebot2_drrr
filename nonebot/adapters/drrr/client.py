"""One room connection. NoneBot owns the lifecycle and all command handling."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from nonebot.exception import ActionFailed, NetworkError

from .config import BotConfig
from .http import HttpSession, RoomUnavailable
from .limits import Deduplicator, HistoryFilter, RateLimiter
from .models import Message, MessageType, Room, User
from .models.message import (
    BanMessage,
    KickMessage,
    MusicMessage,
    NewDescMessage,
    RoomEvent,
    RoomProfileMessage,
    UnbanMessage,
    UserProfileMessage,
)
from .models.user import as_flag
from .parser import Parser
from .socket import SocketIOClient

Predicate = Callable[[str, Any], bool]


@dataclass(eq=False)
class _Waiter:
    events: frozenset[str]
    match: Predicate | None
    future: asyncio.Future[tuple[str, Any]]


class BotClient:
    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self.logger = logging.getLogger(__name__)
        self.name = config.name
        self.room_id = config.room_id
        self.http = HttpSession(
            username=config.name, qps=config.request_interval, cookie_dir=str(config.cookie_dir)
        )
        self.parser = Parser()
        self.message_handler: Callable[[Message], None] | None = None
        self.socket_event_handler: Callable[[str, Any], None] | None = None
        self.connection_handler: Callable[[bool], None] | None = None
        self.room = Room()
        self.own_user: User | None = None
        self.sio: SocketIOClient | None = None
        self.room_connected = False
        self._online = False
        self._leaving = False
        self._room_events = asyncio.Lock()
        self._joining = asyncio.Lock()
        self._recovery: asyncio.Task[None] | None = None
        self._buffered: list[dict] = []
        self._connected_once = False
        self._socket_waiters: list[_Waiter] = []
        self._send_lock = asyncio.Lock()
        self._keepalive: asyncio.Task[None] | None = None
        self._last_public = time.monotonic()
        self.dedup = Deduplicator()
        self.history = HistoryFilter()
        self.sender = RateLimiter(config.throttle)

    async def start(self) -> None:
        if not await self.http.login(self.config.tripcode.get_secret_value()):
            raise NetworkError("Drrr", "Login failed")
        await self.http.update_room_state(self.room)
        if not self.room.room_id:
            if not await self.http.join_room(self.room_id, self.room):
                raise NetworkError("Drrr", "Could not confirm room membership")
        if self.room.room_id != self.room_id:
            raise RoomUnavailable("Account is in a different room")
        self.history.mark_joined()
        await self._load_own_user()
        self.room_connected = True
        if self.config.keepalive_interval:
            self._keepalive = asyncio.create_task(self._keepalive_loop())
        await self._connect_sio()

    async def stop(self) -> None:
        self._end_session()
        tasks = [t for t in (self._recovery, self._keepalive) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._buffered.clear()
        if self.sio:
            await self.sio.wait_closed()
        await self.http.close()

    def _set_online(self, online: bool) -> None:
        if not online:
            for waiter in self._socket_waiters:
                if not waiter.future.done():
                    waiter.future.set_exception(NetworkError("Drrr", "Connection closed"))
            self._socket_waiters.clear()
        if self._online != online:
            self._online = online
            if self.connection_handler:
                self.connection_handler(online)

    async def _connect_sio(self) -> None:
        self.sio = SocketIOClient(
            self.http.session,
            on_connect=self._on_sio_connect,
            on_disconnect=self._on_sio_disconnect,
            on_event=self._on_sio_event,
        )
        self.sio.update_last_time(self.history.join_time)
        await self.sio.run_forever()

    def _on_sio_connect(self) -> None:
        if self._connected_once:
            self._begin_recovery()
        self._connected_once = True
        self._set_online(self.room_connected and not self._leaving)

    async def _on_sio_disconnect(self) -> None:
        self._set_online(False)
        async with self._room_events:
            # A second break mid-rewind must not dispatch buffered commands
            # while offline or advance the cursor past missing history.
            if self._recovery:
                self._recovery.cancel()
                self._recovery = None

    def _begin_recovery(self) -> None:
        if self._recovery is None and not self._leaving:
            self._recovery = asyncio.create_task(self._recovery_timeout())

    async def _recovery_timeout(self) -> None:
        # 旧服务可能省略 rewind-done，与网页一样最多等待十秒。
        await asyncio.sleep(10)
        async with self._room_events:
            if self._recovery is asyncio.current_task():
                await self._finish_recovery()

    async def _finish_recovery(self) -> None:
        timer, self._recovery = self._recovery, None
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        pending, self._buffered = self._buffered, []
        for talk in pending:
            if self._leaving:
                break
            await self._handle_talk(talk)

    async def _on_sio_event(self, event: str, data: Any) -> None:
        """房间事件按到达顺序处理。搜歌等异步响应可唤醒等待中的命令。"""
        if event == "new-talk" and isinstance(data, dict):
            if data.get("roomId") and str(data["roomId"]) != self.room_id:
                return
        self._resolve_socket_waiters(event, data)
        if event == "room-not-exist":
            self.logger.warning("房间 %s 已不存在，停止重连", self.room_id)
            self._end_session()
            self._dispatch_socket_event(event, data)
            return
        if event == "leave":
            # 离房回执有时早于 POST 响应。服务器的终止事件优先于 HTTP 结果。
            await self._handle_leave(data)
            self._dispatch_socket_event(event, data)
            return
        if self._leaving:
            return
        if event not in {"new-talk", "rewind", "rewind-done", "reload"}:
            self._dispatch_socket_event(event, data)
            if event == "not-in-any-room":
                await self._rejoin()
            return
        async with self._room_events:
            if self._leaving:
                return
            self._dispatch_socket_event(event, data)
            if event == "new-talk":
                if self._recovery and isinstance(data, dict):
                    self._buffered.append(data)
                else:
                    await self._handle_talk(data)
            elif event == "rewind":
                self._begin_recovery()
                await self._handle_rewind(data)
            elif event == "rewind-done":
                await self._finish_recovery()
                now = data.get("now") if isinstance(data, dict) else None
                if self.sio and isinstance(now, (int, float)) and math.isfinite(now):
                    self.sio.update_last_time(now)
            elif event == "reload":
                await self._refresh_room()

    def _dispatch_socket_event(self, event: str, data: Any) -> None:
        handler = self.socket_event_handler
        if handler is not None and self.config.raw_events:
            handler(event, deepcopy(data))

    def _resolve_socket_waiters(self, event: str, data: Any) -> None:
        for waiter in tuple(self._socket_waiters):
            if waiter.future.done() or event not in waiter.events:
                continue
            try:
                if waiter.match and not waiter.match(event, data):
                    continue
            except Exception as exc:
                waiter.future.set_exception(exc)
                continue
            waiter.future.set_result((event, deepcopy(data)))
            break  # each incoming response belongs to only one request

    async def emit_socket(self, event: str, data: Any = None) -> None:
        if not isinstance(event, str) or not event.strip():
            raise ValueError("Empty Socket.IO event name")
        if not self._online or not self.sio or not self.sio.is_connected():
            raise NetworkError("Drrr", "Socket.IO is offline")
        await self.sio.send_event(event, data)

    async def socket_request(
        self,
        event: str,
        data: Any,
        response_events: set[str] | frozenset[str],
        *,
        timeout: float = 10,
        predicate: Predicate | None = None,
    ) -> tuple[str, Any]:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Expected a positive finite Socket.IO timeout")
        if not response_events or not all(isinstance(k, str) and k for k in response_events):
            raise ValueError("Missing response event names")
        waiter = _Waiter(
            frozenset(response_events), predicate, asyncio.get_running_loop().create_future()
        )
        self._socket_waiters.append(waiter)
        try:
            await self.emit_socket(event, data)
            return await asyncio.wait_for(waiter.future, timeout)
        finally:
            if waiter in self._socket_waiters:
                self._socket_waiters.remove(waiter)
            waiter.future.cancel()

    async def _handle_talk(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        if data.get("roomId") and str(data["roomId"]) != self.room.room_id:
            return
        try:
            msg = self.parser.talk_to_message(data, self.room)
            if msg is not None:
                await self._process_message(msg)
                if self.sio and msg.time:
                    self.sio.update_last_time(msg.time)
        except Exception:
            self.logger.exception("处理房间消息失败")

    async def _handle_rewind(self, data: Any) -> None:
        talks = data.get("talks") if isinstance(data, dict) else None
        if not isinstance(talks, list):
            return
        for talk in talks:
            if self._leaving:
                break
            await self._handle_talk(talk)

    def _end_session(self) -> None:
        if self._leaving and not self.room_connected:
            return
        self.room_connected = False
        self._leaving = True
        self._set_online(False)
        if self.sio:
            self.sio.close()

    async def _handle_leave(self, data: Any) -> None:
        """仅恢复明确的超时或断线，主动离开、管理操作和未知原因均停止。"""
        reason = data.get("reason") if isinstance(data, dict) else data
        reason = reason.strip().lower() if isinstance(reason, str) else ""
        if not self._leaving and reason in {
            "timeout",
            "disconnect",
            "ping timeout",
            "transport close",
        }:
            self.logger.warning("房间连接中断（%s），尝试恢复原房间", reason)
            await self._rejoin()
            return
        label = {"leave": "leave", "kick": "kick", "ban": "ban", "": "未提供"}.get(
            reason, "其他原因"
        )
        self.logger.warning("服务器通知离房（%s），停止重连", label)
        self._end_session()

    async def _rejoin(self) -> None:
        """只有丢失房间状态时才尝试恢复，合并并发通知。"""
        if self._leaving or self._joining.locked():
            return
        async with self._joining:
            self.room_connected = False
            self._set_online(False)
            self.own_user = None
            for delay in (3, 6, 12, 24, 48, 60):
                await asyncio.sleep(delay)
                if self._leaving:
                    return
                room = Room()
                # 恢复过程中可能已进房但尚未收到快照，不重复提交进房请求。
                try:
                    present = await self.http.update_room_state(room)
                except Exception:
                    self.logger.warning("恢复时暂时无法读取房间状态")
                    continue
                if self._leaving:
                    return
                if not present:
                    try:
                        if not await self.http.join_room(self.room_id, room):
                            continue
                    except RoomUnavailable as exc:
                        self.logger.warning("无法重新进入房间 %s（%s）", self.room_id, exc)
                        self._end_session()
                        return
                    except (NetworkError, OSError, asyncio.TimeoutError):
                        self.logger.warning("重新进房时网络异常，稍后重试")
                        continue
                if self._leaving:
                    return
                if room.room_id != self.room_id:
                    self.logger.error("恢复时检测到不同房间，已停止")
                    self._end_session()
                    return
                self.room = room
                self.history.mark_joined()
                await self._load_own_user()
                if not self._leaving:
                    self.room_connected = True
                    self._set_online(bool(self.sio and self.sio.is_connected()))
                    self.logger.info("重新加入房间【%s】", room.name)
                return
            self.logger.error("无法重新进入房间，停止接收")
            self._end_session()

    async def _refresh_room(self) -> None:
        try:
            present = await self.http.update_room_state(self.room)
        except RoomUnavailable:
            self.logger.warning("Account moved to another room, stopping")
            self._end_session()
            return
        except (NetworkError, OSError, asyncio.TimeoutError):
            self.logger.warning("Could not refresh the Drrr room snapshot")
            return
        if present and self.own_user:
            self.own_user = self.room.users.get(self.own_user.id, self.own_user)

    async def _load_own_user(self) -> None:
        """从房间用户表定位自己的 User 对象。"""
        self.own_user = None
        # 从 /room/?api=json 获取 profile.uid
        try:
            resp = await self.http.request("GET", "/room/?api=json")
            data = resp.json()
            profile = data.get("profile") or {}
            uid = profile.get("id") or profile.get("uid")
            if uid:
                self.own_user = self.room.users.get(str(uid))
        except (OSError, NetworkError, ValueError, AttributeError, asyncio.TimeoutError):
            self.logger.debug("Drrr profile unavailable, checking room members")
        if self.own_user is None:
            matches = [user for user in self.room.users.values() if user.name == self.name]
            if len(matches) == 1:
                self.own_user = matches[0]

    # ------------------------------------------------------------------
    # 消息处理
    # ------------------------------------------------------------------
    async def _process_message(self, msg: Message) -> None:
        """消息统一处理：去重 → 历史过滤 → 状态维护 → 分发。"""
        # 去重
        if msg.id is not None:
            if not self.dedup.check_and_mark(msg.id):
                return

        # 历史过滤（加入房间之前的消息忽略）
        if self.history.is_old(msg.time):
            return

        if msg.is_me or (
            msg.sender
            and self.own_user
            and msg.sender.id == self.own_user.id
            and msg.type
            in (
                MessageType.MESSAGE,
                MessageType.ME,
                MessageType.URL,
                MessageType.DM,
                MessageType.DM_URL,
                MessageType.JOIN,
            )
        ):
            return
        if await self._apply_room_event(msg) and self.message_handler is not None:
            self.message_handler(msg)

    async def _apply_room_event(self, msg: Message) -> bool:
        """先更新本地状态，再由调用者统一分发。资料不足时读快照。"""
        kind, room = msg.type, self.room
        own_id = self.own_user.id if self.own_user else None
        refresh = False
        if isinstance(msg, UserProfileMessage):
            refresh = not msg.changes or not room.apply_user_changes(msg.changes)
        elif isinstance(msg, RoomProfileMessage):
            if msg.profile and isinstance(msg.profile, dict):
                if not room.apply_profile(msg.profile):
                    return False
            else:
                refresh = True
        elif isinstance(msg, NewDescMessage):
            room.description = msg.description
        elif kind == MessageType.SYSTEM and getattr(msg, "reason", "") == "history_marker":
            room.history_since = max(room.history_since, msg.time)
        elif kind == MessageType.JOIN:
            if msg.sender and msg.sender.id and msg.sender.name:
                room.users[msg.sender.id] = msg.sender
            else:
                refresh = True
        elif kind == MessageType.LEAVE:
            if msg.sender and msg.sender.id:
                room.users.pop(msg.sender.id, None)
                if msg.sender.id == own_id:
                    self._end_session()
                    return False
            else:
                refresh = True
        elif kind == MessageType.NEW_HOST:
            if msg.sender and msg.sender.id:
                room.host_id = msg.sender.id
            else:
                refresh = True
        elif isinstance(msg, (KickMessage, BanMessage, UnbanMessage)):
            uid = msg.target.id if isinstance(msg.target, User) else msg.target
            if uid is not None:
                uid = str(uid)
                if kind == MessageType.UNBAN:
                    room.banned_ids.discard(uid)
                else:
                    room.users.pop(uid, None)
                    if kind == MessageType.BAN:
                        room.banned_ids.add(uid)
                    if uid == own_id:
                        self._end_session()
        elif (
            isinstance(msg, RoomEvent)
            and kind == MessageType.GAME_DEFAULT
            and msg.key in ("player", "alive")
        ):
            room.game_defaults[msg.key] = as_flag(msg.value)
        elif isinstance(msg, RoomEvent) and kind in (MessageType.PLAYER, MessageType.ALIVE):
            uid = msg.to.id if isinstance(msg.to, User) else msg.to
            targets: Iterable[User]
            if uid == "all":
                targets = room.users.values()
            elif uid and uid in room.users:
                msg.to = room.users[uid]
                targets = [msg.to]
            else:
                targets = []
                refresh = True
            if msg.value is not None:
                for target in targets:
                    setattr(target, kind.value, as_flag(msg.value))
        elif isinstance(msg, MusicMessage):
            room.music_np = dict(msg.music)
        elif isinstance(msg, RoomEvent) and kind in (
            MessageType.PLAYLIST,
            MessageType.PLAYLIST_ADD,
        ):
            if isinstance(msg.playlist, dict):
                room.playlist = dict(msg.playlist)
        if refresh:
            await self._refresh_room()
            if kind == MessageType.JOIN and msg.sender:
                msg.sender = room.users.get(msg.sender.id, msg.sender)
        if own_id and own_id in room.users:
            self.own_user = room.users[own_id]
        return True

    async def send_forms(self, forms: Iterable[dict[str, Any]], *, idle: bool = False) -> int:
        """Keep each multipart reply together and await the HTTP result."""
        async with self._send_lock:
            sent = 0
            for form in forms:
                if not self._online or not self.room_connected or self._leaving:
                    raise NetworkError("Drrr", "Room is offline")
                await self.sender.acquire()
                if not self._online or not self.room_connected or self._leaving:
                    raise NetworkError("Drrr", "Room disconnected while sending")
                if idle and (not self._online or not self._idle()):
                    return sent
                leaving = form.get("leave") == "leave"
                if leaving:
                    self._leaving = True
                try:
                    if not await self.http.send_post(form):
                        raise ActionFailed(
                            "Drrr", f"Room POST rejected after {sent} accepted part(s)"
                        )
                    sent += 1
                    if leaving:
                        self._end_session()
                    if ("message" in form and "to" not in form) or "music" in form:
                        self._last_public = time.monotonic()
                finally:
                    if leaving and self.room_connected:
                        self._leaving = False
            return sent

    def _idle(self) -> bool:
        return time.monotonic() - self._last_public >= self.config.keepalive_interval

    async def _keepalive_loop(self) -> None:
        while not self._leaving:
            await asyncio.sleep(self.config.keepalive_interval)
            if self._online and self._idle():
                try:
                    await self.send_forms(
                        [{"message": "/me " + self.config.keepalive_message, "loudness": 3}],
                        idle=True,
                    )
                except (ActionFailed, NetworkError):
                    self.logger.warning("Room keepalive failed")

    def find_user(self, name: str | None = None, tc: str | None = None) -> str | None:
        if name:
            user = self.room.users.find_by_name(name, tc=tc)
        elif tc:
            user = self.room.users.find_by_tc(tc)
        else:
            return None
        return user.id if user else None
