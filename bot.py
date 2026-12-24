"""BotClient：机器人门面。

组合以下组件：

- ``HttpSession``：HTTP 操作（登录/进房/发送/PoW/QPS）
- ``SIoClient``：Socket.IO 实时接收（new-talk/rewind/leave 等）
- ``Parser``：原始 JSON → 类型化消息模型
- ``Room``：房间状态
- ``Deduplicator / HistoryFilter``：去重与历史过滤

通过回调把解析后的消息与原始 Socket.IO 事件交给适配器。
同时提供同步出站 API，由 NoneBot 适配器负责对外暴露异步接口。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any, Awaitable, Callable

from core.limits import Deduplicator, HistoryFilter, RateLimiter
from core.logger import MessageLogger, get_logger
from core.parser import Parser
from net.session import HttpSession, RoomUnavailable
from models import Message, MessageType, OutgoingType, Room, User
from models.outgoing import (
    OutgoingBan,
    OutgoingChangeDescription,
    OutgoingChangeTitle,
    OutgoingDmUrl,
    OutgoingDirectMessage,
    OutgoingHandoverHost,
    OutgoingKick,
    OutgoingLegacy,
    OutgoingMessage,
    OutgoingMusic,
    OutgoingUrlMessage,
)
from models.user import as_flag
from sio import SIoClient

ENDPOINT = "https://drrr.com"
WS_URL = "wss://drrr.com/conn/"
CHAR_LIMIT = 140


class BotClient:
    """drrr 聊天室机器人门面。"""

    def __init__(
        self,
        *,
        config,
        logger: logging.Logger | None = None,
    ) -> None:
        self.logger = logger or get_logger("bot")
        self.config = config
        self.name = config.name
        self.tc = config.tc
        self.avatar = config.avatar
        self.room_id = config.room_id
        self.throttle = max(config.throttle, 0.0)
        self.admins = list(config.admin_tc)

        # 组件
        self.http = HttpSession(
            username=self.name, qps=config.qps, logger=self.logger
        )
        self.parser = Parser(self.logger)
        self.message_handler: Callable[[Message], Awaitable[None]] | None = None
        self.socket_event_handler: Callable[[str, Any], Awaitable[None]] | None = None
        self.room = Room()
        self.own_user: User | None = None
        self.room_connected = False
        self._leaving = False
        self._room_events = asyncio.Lock()
        self._joining = asyncio.Lock()
        self._recovery: asyncio.Task | None = None
        self._buffered: list[dict] = []
        self._connected_once = False
        self._connection_listeners: list[Callable[[bool], None]] = []
        self.keepalive_interval = getattr(config, "keepalive_interval", 300)
        self._last_public = time.monotonic()
        self._keepalive_pending = False
        self.restart_requested = False

        # 基础设施
        self.dedup = Deduplicator()
        self.history = HistoryFilter()
        self.sender = RateLimiter(self.throttle)
        self.messages_log = MessageLogger()

        # Socket.IO 客户端（登录后创建）
        self.sio: SIoClient | None = None

        # 发送队列与任务
        self._send_queue: asyncio.Queue = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """启动机器人：登录 → 进房 → 连接 Socket.IO → 接收循环。"""
        self._loop = asyncio.get_running_loop()
        self.logger.info("启动中（用户：%s，房间：%s）", self.name, self.room_id)

        if not await self.http.login(self.tc):
            self.logger.error("登录失败，程序退出")
            self.restart_requested = True
            return

        # 判断是否已在房间中
        await self.http.update_room_state(self.room)
        if self.room.room_id and self.room.room_id != self.room_id:
            self.logger.error("缓存会话仍在另一房间，已停止以避免在错误房间运行")
            return
        if self.room.room_id:
            self.room_connected = True
            self.logger.info("已连接房间【%s】", self.room.name)
        else:
            try:
                joined = await self.http.join_room(self.room_id, self.room)
            except RoomUnavailable as exc:
                self.logger.warning("无法进入房间 %s（%s）", self.room_id, exc)
                return
            if not joined:
                self.logger.error("进入房间失败，程序退出")
                self.restart_requested = True
                return
            self.room_connected = True

        # 记录加入时刻（过滤历史消息）并设置 own_user
        self.history.mark_joined()
        await self._load_own_user()

        # 启动发送循环
        self._tasks.append(asyncio.create_task(self._send_loop()))
        if self.keepalive_interval > 0:
            self._last_public = time.monotonic()
            self._tasks.append(asyncio.create_task(self._keepalive_loop()))
            self.logger.info("已启用房间保活，公屏静默 %d 秒后发送小字", self.keepalive_interval)

        # 发送启动公告（房间内广播 /me）
        self.me("drrr-bot已启动")

        # 连接 Socket.IO 并开始接收
        await self._connect_sio()

    async def stop(self) -> None:
        """停止机器人并清理资源。"""
        self.logger.info("正在停止...")
        self._leaving = True
        self.room_connected = False
        for _, _, future in tuple(self._socket_waiters):
            if not future.done():
                future.set_exception(RuntimeError("Drrr client stopped"))
        self._socket_waiters.clear()
        if self.sio:
            self.sio.close(notify=False)
            if isinstance(self.sio, SIoClient):
                await self.sio.wait_closed()
        if self._recovery:
            self._recovery.cancel()
            await asyncio.gather(self._recovery, return_exceptions=True)
            self._recovery = None
        self._buffered.clear()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.http.close()
        self.messages_log.close()

    # ------------------------------------------------------------------
    # Socket.IO
    # ------------------------------------------------------------------
    async def _connect_sio(self) -> None:
        """创建并启动 Socket.IO 客户端。"""
        self.sio = SIoClient(
            url=WS_URL,
            headers=self._build_ws_headers(),
            impersonate="chrome",
            logger=self.logger,
        )
        self.sio.update_last_time(self.history.join_time)
        self.sio.on_connect(self._on_sio_connect)
        self.sio.on_event(self._on_sio_event)
        self.sio.on_disconnect(self._on_sio_disconnect)

        config_payload = {
            "webpush_config": None,
            "push_all_messages": False,
        }
        self.logger.info("连接 Socket.IO ...")
        await self.sio.run_forever(config_payload)
        self.logger.info("Socket.IO 已停止")

    def _build_ws_headers(self) -> dict[str, str]:
        """构造 WebSocket 握手头（携带登录 cookie）。"""
        headers = {"User-Agent": self.http.ua}
        try:
            cookie_str = "; ".join(
                f"{k}={v}" for k, v in self.http.session.cookies.items()
            )
        except Exception:
            cookie_str = ""
        if cookie_str:
            headers["Cookie"] = cookie_str
        return headers

    def _on_sio_connect(self) -> None:
        if self._connected_once:
            self._begin_recovery()
        self._connected_once = True
        self._notify_connection(True)

    async def _on_sio_disconnect(self) -> None:
        self.logger.warning("Socket.IO 连接断开，等待自动重连")
        self._notify_connection(False)
        async with self._room_events:
            await self._finish_recovery()

    def add_connection_listener(self, callback: Callable[[bool], None]) -> None:
        """Register a callback for Socket.IO namespace connection changes."""
        self._connection_listeners.append(callback)

    def _notify_connection(self, connected: bool) -> None:
        for callback in tuple(self._connection_listeners):
            try:
                callback(connected)
            except Exception:
                self.logger.exception("连接状态回调失败")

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
        self._resolve_socket_waiters(event, data)
        if event == "room-not-exist":
            self.logger.warning("房间 %s 已不存在，停止重连", self.room_id)
            self._end_session()
            await self._dispatch_socket_event(event, data)
            return
        if event == "leave":
            # 离房回执有时早于 POST 响应。服务器的终止事件优先于 HTTP 结果。
            await self._handle_leave(data)
            await self._dispatch_socket_event(event, data)
            return
        if self._leaving:
            return
        if event not in {"new-talk", "rewind", "rewind-done", "reload"}:
            await self._dispatch_socket_event(event, data)
            if event == "not-in-any-room":
                await self._rejoin()
            return
        async with self._room_events:
            if self._leaving:
                return
            await self._dispatch_socket_event(event, data)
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

    async def _dispatch_socket_event(self, event: str, data: Any) -> None:
        handler = self.socket_event_handler
        if handler is not None:
            await handler(event, data)

    def _resolve_socket_waiters(self, event: str, data: Any) -> None:
        for response_events, predicate, future in tuple(self._socket_waiters):
            if future.done() or event not in response_events:
                continue
            try:
                if predicate is not None and not predicate(event, data):
                    continue
            except Exception:
                self.logger.exception("Socket.IO response predicate failed: %s", event)
                continue
            future.set_result((event, data))

    def emit_socket(self, event: str, data: Any = None) -> None:
        """Emit a Drrr Socket.IO event on the active room connection."""
        if not self.sio:
            raise RuntimeError("Drrr Socket.IO connection has not started")
        if not event:
            raise ValueError("Socket.IO event name cannot be empty")
        if not self.sio.is_connected():
            raise RuntimeError("Drrr Socket.IO connection is not active")
        self.sio.send_event(event, data)

    async def socket_request(
        self,
        event: str,
        data: Any,
        response_events: set[str] | frozenset[str],
        *,
        timeout: float = 10,
        predicate: Callable[[str, Any], bool] | None = None,
    ) -> tuple[str, Any]:
        """Emit a Socket.IO event and wait for its matching Drrr response."""
        if timeout <= 0:
            raise ValueError("Socket.IO request timeout must be positive")
        expected = frozenset(response_events)
        if not expected:
            raise ValueError("At least one response event is required")
        future = asyncio.get_running_loop().create_future()
        waiter = (expected, predicate, future)
        self._socket_waiters.append(waiter)
        try:
            self.emit_socket(event, data)
            return await asyncio.wait_for(future, timeout)
        finally:
            if waiter in self._socket_waiters:
                self._socket_waiters.remove(waiter)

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
        if self.sio:
            self.sio.close(notify=False)

    async def _handle_leave(self, data: Any) -> None:
        """仅恢复明确的超时或断线，主动离开、管理操作和未知原因均停止。"""
        reason = data.get("reason") if isinstance(data, dict) else data
        reason = reason.strip().lower() if isinstance(reason, str) else ""
        if not self._leaving and reason in {"timeout", "disconnect", "ping timeout", "transport close"}:
            self.logger.warning("房间连接中断（%s），尝试恢复原房间", reason)
            await self._rejoin()
            return
        label = {"leave": "leave", "kick": "kick", "ban": "ban", "": "未提供"}.get(reason, "其他原因")
        self.logger.warning("服务器通知离房（%s），停止重连", label)
        self._end_session()

    async def _rejoin(self) -> None:
        """只有丢失房间状态时才尝试恢复，合并并发通知。"""
        if self._leaving or self._joining.locked():
            return
        async with self._joining:
            self.room_connected = False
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
                    except (OSError, TimeoutError):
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
                    self.logger.info("重新加入房间【%s】", room.name)
                return
            self.logger.error("无法重新进入房间，停止接收")
            self._end_session()

    async def _refresh_room(self) -> None:
        if await self.http.update_room_state(self.room) and self.own_user:
            self.own_user = self.room.users.get(self.own_user.id, self.own_user)

    async def _load_own_user(self) -> None:
        """从房间用户表定位自己的 User 对象。"""
        self.own_user = None
        # 从 /room/?api=json 获取 profile.uid
        try:
            await self.http._throttle()
            resp = await self.http.session.get(f"{ENDPOINT}/room/?api=json")
            data = resp.json()
            profile = data.get("profile") or {}
            uid = profile.get("id") or profile.get("uid")
            if uid:
                self.own_user = self.room.users.get(str(uid))
            if self.own_user is None:
                matches = [user for user in self.room.users.values() if user.name == self.name]
                if len(matches) == 1:
                    self.own_user = matches[0]
        except Exception:
            self.logger.debug("获取 own_user 失败", exc_info=True)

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
        if msg.time and msg.time < self.history.join_time:
            return

        if msg.is_me or (msg.sender and self.own_user and msg.sender.id == self.own_user.id
                         and msg.type in (MessageType.MESSAGE, MessageType.ME, MessageType.URL,
                                          MessageType.DM, MessageType.DM_URL, MessageType.JOIN)):
            return
        # /stop 退出命令
        if (msg.type in (MessageType.MESSAGE, MessageType.ME, MessageType.DM)
                and msg.content == "/stop" and msg.sender and msg.sender.tc not in ("", "无")
                and msg.sender.tc in self.admins):
            self._leaving = True
            self.send("已停止运行")
            try:
                await asyncio.wait_for(self._send_queue.join(), timeout=8)
            except TimeoutError:
                self.logger.warning("等待发送队列清空超时")
            self._end_session()
            return

        # 日志（控制台 + CSV 落盘）
        words = (msg.content or "").split(maxsplit=1)
        if (words and msg.content != "keep"
                and msg.type not in (MessageType.DM, MessageType.DM_URL, MessageType.ASYNC_RESPONSE)
                and words[0] not in {"/写信", "/兑换", "/加管理员", "/删管理员", "/更改tc", "/导入"}):
            user = msg.sender.name if msg.sender else "系统消息"
            self.logger.info("%s | %s", user, msg.content)
            tripcode = msg.sender.tc if msg.sender else ""
            self.messages_log.log(user, tripcode, msg.content)

        if await self._apply_room_event(msg) and self.message_handler is not None:
            await self.message_handler(msg)

    async def _apply_room_event(self, msg: Message) -> bool:
        """先更新本地状态，再由调用者统一分发。资料不足时读快照。"""
        kind, room = msg.type, self.room
        own_id = getattr(self.own_user, "id", None)
        refresh = False
        if kind == MessageType.USER_PROFILE:
            refresh = not msg.changes or not room.apply_user_changes(msg.changes)
        elif kind == MessageType.ROOM_PROFILE:
            if msg.profile and isinstance(msg.profile, dict):
                if not room.apply_profile(msg.profile):
                    return False
            else:
                refresh = True
        elif kind == MessageType.NEW_DESCRIPTION:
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
        elif kind in (MessageType.KICK, MessageType.BAN, MessageType.UNBAN):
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
        elif kind == MessageType.GAME_DEFAULT and msg.key in ("player", "alive"):
            room.game_defaults[msg.key] = as_flag(msg.value)
        elif kind in (MessageType.PLAYER, MessageType.ALIVE):
            uid = msg.to.id if msg.to else None
            if uid == "all":
                targets = room.users.values()
            elif uid in room.users:
                msg.to = room.users[uid]
                targets = [msg.to]
            else:
                targets = []
                refresh = True
            if msg.value is not None:
                for target in targets:
                    setattr(target, kind.value, as_flag(msg.value))
        elif kind == MessageType.MUSIC:
            room.music_np = dict(msg.music)
        elif kind in (MessageType.PLAYLIST, MessageType.PLAYLIST_ADD):
            if isinstance(msg.playlist, dict):
                room.playlist = dict(msg.playlist)
        if refresh:
            await self._refresh_room()
            if kind == MessageType.JOIN and msg.sender:
                msg.sender = room.users.get(msg.sender.id, msg.sender)
        if own_id in room.users:
            self.own_user = room.users[own_id]
        return True

    # ------------------------------------------------------------------
    # 发送队列
    # ------------------------------------------------------------------
    def _keepalive_due(self) -> bool:
        return bool(self.keepalive_interval > 0 and self.room_connected and not self._leaving
                    and self.room.room_id == self.room_id and self.sio and self.sio.is_connected()
                    and time.monotonic() - self._last_public >= self.keepalive_interval)

    async def _keepalive_loop(self) -> None:
        """Socket.IO 的 pong 只保连接，房间另需实际发言。与普通消息共用限速队列。"""
        while True:
            wait = self.keepalive_interval - (time.monotonic() - self._last_public)
            await asyncio.sleep(wait if wait > 0 else 15)
            if not self._keepalive_pending and self._keepalive_due():
                self._keepalive_pending = True
                self._enqueue(OutgoingLegacy(type=OutgoingType.KEEPALIVE))

    async def _send_loop(self) -> None:
        """发送循环：按 throttle 间隔消费发送队列。"""
        self.logger.debug("发送循环启动")
        while True:
            item = await self._send_queue.get()
            try:
                await self.sender.acquire()
                await self._do_send(item)
            except Exception:
                self.logger.exception("发送失败: %s", item.type)
            finally:
                if item.type == OutgoingType.KEEPALIVE:
                    self._keepalive_pending = False
                self._send_queue.task_done()

    async def _do_send(self, item: Any) -> None:
        """根据出站类型组装并发送 HTTP POST。"""
        if not self.room_connected:
            self.logger.warning("尚未连接房间，丢弃出站消息")
            return

        t = item.type
        if t == OutgoingType.MESSAGE:
            data = {"message": item.msg}
        elif t == OutgoingType.KEEPALIVE:
            if not self._keepalive_due():
                return
            data = {"message": "/me 喝口水，休息一下～", "loudness": 3}
        elif t == OutgoingType.DM:
            data = {"message": item.msg, "to": item.receiver}
        elif t == OutgoingType.URL:
            data = {"message": item.msg, "url": item.url}
        elif t == OutgoingType.DM_URL:
            data = {"message": item.msg, "url": item.url, "to": item.receiver}
        elif t == OutgoingType.MUSIC:
            data = {"music": "music", "name": item.name, "url": item.url}
        elif t == OutgoingType.HANDOVER_HOST:
            data = {"new_host": item.receiver}
        elif t == OutgoingType.KICK:
            data = {"kick": item.receiver}
        elif t == OutgoingType.BAN:
            data = {"ban": item.receiver}
        elif t == OutgoingType.CHANGE_TITLE:
            data = {"room_name": item.title}
        elif t == OutgoingType.CHANGE_DESCRIPTION:
            data = {"room_description": item.description}
        elif t == OutgoingType.UNBAN:
            data = {"unban": item.receiver}
        elif t == OutgoingType.LEAVE:
            data = {"leave": "leave"}
        elif t == OutgoingType.MUSIC_SKIP:
            data = {"message": "/skip"}
        elif t == OutgoingType.ROOM_LIMIT:
            data = {"room_limit": item.receiver}
        elif t == OutgoingType.DJ_MODE:
            data = {"dj_mode": item.receiver}
        elif t == OutgoingType.MUSIC_FULL_MODE:
            data = {"music_full_mode": item.receiver}
        elif t == OutgoingType.LEGACY:
            data = item.data
        else:
            self.logger.error("未知出站类型: %s", t)
            return

        leaving = data.get("leave") == "leave"
        if leaving:
            self._leaving = True
        try:
            ok = await self.http.send_post(data)
            if ok and (("message" in data and "to" not in data) or t == OutgoingType.MUSIC):
                self._last_public = time.monotonic()
            if t == OutgoingType.KEEPALIVE and ok:
                self.logger.info("房间保活消息提交成功")
            if leaving and ok:
                self._end_session()
        finally:
            if leaving and self.room_connected:
                self._leaving = False
        if not ok:
            self.logger.warning("发送未成功: %s", t)

    def _enqueue(self, item: Any) -> None:
        """把出站消息放入发送队列（线程安全）。"""
        if self._loop and self._loop.is_running():
            try:
                if asyncio.get_running_loop() is self._loop:
                    self._send_queue.put_nowait(item)
                    return
            except RuntimeError:
                pass  # 从模块的定时器线程调用
            self._loop.call_soon_threadsafe(self._send_queue.put_nowait, item)
        else:
            self._send_queue.put_nowait(item)

    def _chunk_and_enqueue(self, text: str, builder, *, prefix: str = "") -> None:
        """每条消息连同动作前缀最多 140 个字符。"""
        size = CHAR_LIMIT - len(prefix)
        for start in range(0, len(text), size):
            self._enqueue(builder(prefix + text[start:start + size]))

    # ------------------------------------------------------------------
    # 对外 API（同步，线程安全）
    # ------------------------------------------------------------------
    def send(self, msg: str, *, plain: bool = False) -> None:
        """单行公屏通知用小字，多行、链接、指令和明确的普通发言保留原样。"""
        if not plain:
            if msg.startswith("/me "):
                return self.me(msg[4:])
            if ("\n" not in msg and "\r" not in msg and not msg.startswith("/")
                    and "https://" not in msg and "http://" not in msg):
                return self.me(msg)
        self._chunk_and_enqueue(msg, lambda c: OutgoingMessage(msg=c))

    def whisper(self, msg: str) -> None:
        """发送轻声公屏消息，私密内容请使用 dm。"""
        self._chunk_and_enqueue(msg, lambda c: OutgoingLegacy(data={"message": c, "loudness": 3}))

    def mention(self, receiver: str, msg: str) -> None:
        """在首段公开发言中提醒当前房间的一名用户。"""
        user = self.room.users.get(str(receiver))
        if not user or not user.name:
            raise ValueError("提醒对象不在房间内")
        text = f"@{user.name} {msg}"
        self._enqueue(OutgoingLegacy(data={"message": text[:CHAR_LIMIT], "mention": user.id}))
        self.send(text[CHAR_LIMIT:], plain=True)

    def me(self, msg: str) -> None:
        """动作指令后需要空格，尤其是正文以英文开头时。"""
        self._chunk_and_enqueue(msg.lstrip(" "), lambda c: OutgoingMessage(msg=c), prefix="/me ")

    def dm(self, receiver: str, msg: str) -> None:
        """发送私信。"""
        self._chunk_and_enqueue(
            msg, lambda c: OutgoingDirectMessage(msg=c, receiver=receiver)
        )

    def send_url(self, msg: str, url: str) -> None:
        """发送带链接的消息（链接追加在最后一块）。"""
        chunked = [msg[i : i + CHAR_LIMIT] for i in range(0, len(msg), CHAR_LIMIT)] or [""]
        if len(chunked) == 1:
            self._enqueue(OutgoingUrlMessage(msg=chunked[0], url=url))
            return
        for c in chunked[:-1]:
            self._enqueue(OutgoingMessage(msg=c))
        self._enqueue(OutgoingUrlMessage(msg=chunked[-1], url=url))

    def dm_url(self, receiver: str, msg: str, url: str) -> None:
        """发送带链接的私信。"""
        chunked = [msg[i : i + CHAR_LIMIT] for i in range(0, len(msg), CHAR_LIMIT)] or [""]
        if len(chunked) == 1:
            self._enqueue(OutgoingDmUrl(msg=chunked[0], receiver=receiver, url=url))
            return
        for c in chunked[:-1]:
            self._enqueue(OutgoingDirectMessage(msg=c, receiver=receiver))
        self._enqueue(OutgoingDmUrl(msg=chunked[-1], receiver=receiver, url=url))

    def music(self, name: str, url: str) -> None:
        """点歌。"""
        self._enqueue(OutgoingMusic(name=name, url=url))

    def chown(self, receiver: str) -> None:
        """转让房主。"""
        self._enqueue(OutgoingHandoverHost(receiver=receiver))

    def kick(self, receiver: str) -> None:
        """踢人。"""
        self._enqueue(OutgoingKick(receiver=receiver))

    def ban(self, receiver: str) -> None:
        """封禁。"""
        self._enqueue(OutgoingBan(receiver=receiver))

    def unban(self, receiver: str) -> None:
        """解封。"""
        self._enqueue(OutgoingLegacy(data={"unban": receiver}))

    def title(self, name: str) -> None:
        """修改房间名。"""
        self._enqueue(OutgoingChangeTitle(title=name))

    def desc(self, description: str) -> None:
        """修改房间描述。"""
        self._enqueue(OutgoingChangeDescription(description=description))

    def leave_room(self) -> None:
        """离开房间。"""
        self._enqueue(OutgoingLegacy(data={"leave": "leave"}))

    def music_skip(self) -> None:
        """切歌。"""
        self._enqueue(OutgoingLegacy(data={"message": "/skip"}))

    def room_theme(self, theme: str) -> None:
        if theme not in {"dark", "light", "description"}:
            raise ValueError("未知房间主题")
        self._enqueue(OutgoingLegacy(data={"theme": theme}))

    def _game_flag(self, key: str, enabled: bool) -> str:
        if key not in ("player", "alive") or type(enabled) is not bool:
            raise ValueError("仅支持玩家、存活两种布尔状态")
        if not self.room.game_room or not self.own_user or not self.room.is_host(self.own_user.id):
            raise PermissionError("仅在游戏房且机器人为房主时可用")
        return "true" if enabled else "false"

    def _require_host(self) -> None:
        if not self.own_user or not self.room.is_host(self.own_user.id):
            raise PermissionError("请先确认机器人是本房房主")

    def toggle_knock_limit(self, enabled: bool) -> None:
        self._require_host()
        if type(enabled) is not bool:
            raise ValueError("敲门限制只接受布尔值")
        self._enqueue(OutgoingLegacy(data={"knock_limit": "true" if enabled else "false"}))

    def hide_earlier_messages(self) -> None:
        """不可撤销。模块应先取得发令者确认。"""
        self._require_host()
        self._enqueue(OutgoingLegacy(data={"history_marker": 1}))

    def set_game_state(self, receiver: str, key: str, enabled: bool) -> None:
        """请求变更单个成员或全员状态，待服务器事件确认后再更新本地缓存。"""
        value = self._game_flag(key, enabled)
        if receiver != "all" and str(receiver) not in self.room.users:
            raise ValueError("目标用户不在房间内")
        self._enqueue(OutgoingLegacy(data={"to": str(receiver), key: value}))

    def set_game_default(self, key: str, enabled: bool) -> None:
        value = self._game_flag(key, enabled)
        self._enqueue(OutgoingLegacy(data={"default[key]": key, "default[value]": value}))

    def room_limit(self, limit: int) -> None:
        """修改房间人数上限。"""
        self._enqueue(OutgoingLegacy(data={"room_limit": str(limit)}))

    def toggle_dj_mode(self, enabled: bool = True) -> None:
        """切换 DJ 模式。"""
        # 与网页表单一致。Python 布尔值编码成 True/False 时服务端会把二者都当作关闭。
        self._enqueue(OutgoingLegacy(data={"dj_mode": "true" if enabled else "false"}))

    def toggle_music_full_mode(self, enabled: bool = True) -> None:
        """切换高品质音乐模式（按完整时长排队）。"""
        self._enqueue(OutgoingLegacy(data={"music_full_mode": "true" if enabled else "false"}))

    def find_user(self, name: str | None = None, tc: str | None = None) -> str | None:
        """按用户名或 tripcode 查找用户 ID。"""
        for user in self.room.users.values():
            if tc and user.tc == tc:
                return user.id
            if name and user.name == name:
                return user.id
        return None

    def findUser(self, name: str | None = None, tc: str | None = None) -> str | None:
        """兼容旧版命名。"""
        return self.find_user(name=name, tc=tc)
