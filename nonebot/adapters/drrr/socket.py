"""Drrr's default Socket.IO namespace over the account's async HTTP session."""

from __future__ import annotations

import asyncio
import json
import math
import random
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack
from typing import Any

from nonebot.drivers import Timeout, WebSocket
from nonebot.exception import NetworkError, WebSocketClosed

from .http import HttpSession
from .log import log

WS_URL = "wss://drrr.com/conn/"


class NamespaceRejected(ConnectionRefusedError):
    """The server explicitly refused the default Socket.IO namespace."""


class SocketIOClient:
    """Handle Engine.IO v4 heartbeat, Drrr recovery cursors and event ACKs."""

    def __init__(
        self,
        session: HttpSession,
        *,
        on_connect: Callable[[], None],
        on_disconnect: Callable[[], Awaitable[None]],
        on_event: Callable[[str, Any], Coroutine[Any, Any, None]],
        url: str = WS_URL,
    ) -> None:
        self.session = session
        self.url = url
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.on_event = on_event
        self.last_time: float = 0.0
        self._ws: WebSocket | None = None
        self._ready = False
        self._closed = asyncio.Event()
        self._runner: asyncio.Task | None = None
        self._connection: asyncio.Task[None] | None = None
        self._pending: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()
        self._retry_delay = 1.0

    def update_last_time(self, timestamp: float) -> None:
        if math.isfinite(timestamp):
            self.last_time = max(self.last_time, timestamp)

    def is_connected(self) -> bool:
        return (
            self._ready
            and self._ws is not None
            and not self._ws.closed
            and not self._closed.is_set()
        )

    async def _write(self, packet: str) -> None:
        ws = self._ws
        async with self._write_lock:
            if not ws or ws is not self._ws or ws.closed or self._closed.is_set():
                raise NetworkError("Drrr", "Socket.IO disconnected")
            try:
                async with asyncio.timeout(10):
                    await ws.send_text(packet)
            except Exception as exc:
                raise NetworkError("Drrr", "Socket.IO send failed") from exc

    async def send_event(self, event: str, data: Any = None) -> None:
        args = [event] if data is None else [event, data]
        await self._write("42" + json.dumps(args, ensure_ascii=False, allow_nan=False))

    async def run_forever(self) -> None:
        """Only transient connection failures trigger retries. Close interrupts backoff."""
        if self._runner:
            raise RuntimeError("Socket.IO is already running")
        self._runner = asyncio.current_task()
        try:
            while not self._closed.is_set():
                self._connection = asyncio.create_task(self._connect_once())
                try:
                    await self._connection
                except asyncio.CancelledError:
                    if not self._closed.is_set():
                        raise
                except NamespaceRejected:
                    raise
                except (TimeoutError, WebSocketClosed, OSError, NetworkError, ValueError) as exc:
                    log("WARNING", "Drrr socket closed (%s), reconnecting", type(exc).__name__)
                finally:
                    self._connection = None
                if self._closed.is_set():
                    break
                delay = self._retry_delay
                try:
                    await asyncio.wait_for(self._closed.wait(), timeout=delay)
                except TimeoutError:
                    self._retry_delay = min(60, 2 * delay + random.random())
        finally:
            self._runner = None
            self.close()

    async def _connect_once(self) -> None:
        request = self.session.prepare(
            "GET",
            self.url,
            params={"EIO": "4", "transport": "websocket", "version": "4.1"},
            timeout=Timeout(connect=15, read=None, close=5),
            ping_interval=25,
        )
        async with AsyncExitStack() as stack:
            try:
                # Some drivers apply the WebSocket timeout only to reads.
                async with asyncio.timeout(15):
                    ws = await stack.enter_async_context(self.session.adapter.websocket(request))
            except Exception as exc:
                raise NetworkError("Drrr", f"WebSocket open failed ({type(exc).__name__})") from exc
            self._ws = ws
            try:
                heartbeat = await asyncio.wait_for(self._handshake(ws), timeout=25)
                if self._closed.is_set():
                    return
                self._retry_delay = 1
                self._ready = True
                self.on_connect()
                while not self._closed.is_set():
                    frame = await self._receive(ws, heartbeat)
                    await self._handle_frame(frame)
            finally:
                ready, self._ready = self._ready, False
                self._ws = None
                if ready and not self._closed.is_set():
                    await self.on_disconnect()

    @staticmethod
    async def _receive(ws: WebSocket, seconds: float) -> str:
        try:
            async with asyncio.timeout(seconds):
                return await ws.receive_text()
        except (TimeoutError, WebSocketClosed):
            raise
        except Exception as exc:
            raise NetworkError("Drrr", f"WebSocket read failed ({type(exc).__name__})") from exc

    async def _handshake(self, ws: WebSocket) -> float:
        frame = await self._receive(ws, 15)
        if not frame.startswith("0"):
            raise ConnectionError("Expected an Engine.IO open frame")
        info = json.loads(frame[1:])
        if not isinstance(info, dict) or not info.get("sid"):
            raise ConnectionError("Missing Engine.IO session ID")
        interval = info.get("pingInterval", 25000)
        timeout = info.get("pingTimeout", 20000)
        if not all(
            type(n) in (float, int) and math.isfinite(n) and n > 0 for n in (interval, timeout)
        ):
            raise ConnectionError("Invalid Engine.IO heartbeat settings")

        # Drrr expects the last received timestamp in the namespace connect packet.
        await self._write("40" + json.dumps({"last_time": self.last_time}))
        while True:
            frame = await self._receive(ws, 10)
            if frame.startswith("40"):
                break
            if frame.startswith("44"):
                raise NamespaceRejected("Socket.IO namespace rejected")
            if not frame.startswith("2"):
                raise ConnectionError("Expected a Socket.IO connect frame")
            await self._handle_frame(frame)
        await self.send_event(
            "config",
            {
                "push_enabled": False,
                "webpush_config": None,
                "push_all_messages": False,
            },
        )
        return (interval + timeout) / 1000.0 + 5

    async def _handle_frame(self, frame: str) -> None:
        if frame.startswith("2"):
            await self._write("3" + frame[1:])
            return
        if frame.startswith("44"):
            raise NamespaceRejected("Socket.IO namespace rejected")
        if not frame or frame.startswith(("1", "41")):
            raise ConnectionError("Drrr closed the connection")
        if not frame.startswith("42"):
            return
        # Socket.IO 42<optional numeric ack id>["event", ...args].
        index = 2
        while index < len(frame) and frame[index] in "0123456789":
            index += 1
        ack = frame[2:index]
        try:
            payload = json.loads(frame[index:])
        except ValueError:
            log("WARNING", "Ignoring malformed Socket.IO event")
            return
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], str):
            log("WARNING", "Ignoring invalid Socket.IO event")
            return
        name, *args = payload
        data = args[0] if len(args) == 1 else args or None
        # Room snapshot reads may be slow. They must not delay pongs or ACKs.
        task = asyncio.create_task(self.on_event(name, data))
        self._pending.add(task)
        task.add_done_callback(self._completed)
        if ack:
            await self._write("43" + ack + "[]")

    def _completed(self, task: asyncio.Task[None]) -> None:
        self._pending.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            log("ERROR", "Socket event failed", exception=exc)

    def close(self) -> None:
        self._closed.set()
        if self._connection and self._connection is not asyncio.current_task():
            self._connection.cancel()

    async def wait_closed(self) -> None:
        if self._runner and self._runner is not asyncio.current_task():
            await asyncio.gather(self._runner, return_exceptions=True)
        pending = self._pending - {asyncio.current_task()}
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
