"""Exercise Engine.IO and Socket.IO with frames and an actual loopback server."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from nonebot.config import Config, Env
from nonebot.drivers.aiohttp import Driver as AiohttpDriver
from websockets.asyncio.server import serve

from nonebot.adapters.drrr import Adapter, AdapterConfig
from nonebot.adapters.drrr.http import HttpSession
from nonebot.adapters.drrr.socket import SocketIOClient

OPEN = '0{"sid":"s1","pingInterval":25000,"pingTimeout":20000}'


class SocketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = SocketIOClient(
            Mock(), on_connect=Mock(), on_disconnect=AsyncMock(), on_event=AsyncMock()
        )

    async def asyncTearDown(self):
        self.socket.close()
        await self.socket.wait_closed()

    async def test_real_connection_reconnect_cursor_ping_config_and_ack(self):
        # No Drrr traffic. This test uses a real WebSocket and the same HTTP
        # session as the adapter, including a synthetic local cookie.
        frames = []
        requests = []
        complete = asyncio.Event()

        async def server(ws):
            requests.append(ws.request)
            await ws.send(OPEN)
            frames.append(await ws.recv())
            await ws.send("2")
            frames.append(await ws.recv())
            await ws.send('40{"sid":"namespace"}')
            frames.append(await ws.recv())
            if len(requests) == 1:
                await ws.send(['420["event",', "1,2]"])
                frames.append(await ws.recv())
                await ws.send("41")
            else:
                complete.set()
            await ws.wait_closed()

        async def event(name, data):
            self.socket.update_last_time(102)
            self.socket.update_last_time(90)
            self.socket.session.cookies.set("demo", "refreshed")

        self.socket.on_event = AsyncMock(side_effect=event)
        self.socket.update_last_time(101)
        with patch.dict(os.environ, {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}):
            async with serve(server, "127.0.0.1", 0) as local:
                port = local.sockets[0].getsockname()[1]
                driver = AiohttpDriver(Env(_env_file=None), Config(_env_file=None))
                http = HttpSession(Adapter(driver, settings=AdapterConfig()), username="Tester")
                http.cookies.set("demo", "fixture")
                self.socket.session = http
                self.socket.url = f"ws://127.0.0.1:{port}/conn/"
                runner = asyncio.create_task(self.socket.run_forever())
                try:
                    await asyncio.wait_for(complete.wait(), timeout=8)
                finally:
                    self.socket.close()
                    await asyncio.wait_for(runner, timeout=5)
                    await http.close()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].headers["Cookie"], "demo=fixture")
        self.assertEqual(requests[1].headers["Cookie"], "demo=refreshed")
        endpoint = urlsplit(requests[0].path)
        self.assertEqual(endpoint.path, "/conn/")
        self.assertEqual(
            parse_qs(endpoint.query), {"EIO": ["4"], "transport": ["websocket"], "version": ["4.1"]}
        )
        self.assertTrue(frames[0].startswith("40"))
        self.assertEqual(json.loads(frames[0][2:]), {"last_time": 101})
        self.assertEqual(frames[1], "3")
        self.assertEqual(
            json.loads(frames[2][2:]),
            [
                "config",
                {"push_enabled": False, "webpush_config": None, "push_all_messages": False},
            ],
        )
        self.socket.on_event.assert_awaited_once_with("event", [1, 2])
        self.assertEqual(frames[3], "430[]")
        self.assertEqual(json.loads(frames[4][2:]), {"last_time": 102})
        self.assertEqual(self.socket.on_connect.call_count, 2)
        self.socket.on_disconnect.assert_awaited_once()
        self.assertFalse(self.socket.is_connected())
        self.assertFalse(self.socket._pending)

    async def test_namespace_rejection_does_not_register_a_bot(self):
        ws = AsyncMock()
        ws.receive_text.side_effect = [OPEN, '44{"message":"refused"}']
        self.socket._write = AsyncMock()
        with self.assertRaises(ConnectionRefusedError):
            await self.socket._handshake(ws)
        self.socket.on_connect.assert_not_called()

    async def test_bad_heartbeat_is_rejected(self):
        ws = AsyncMock()
        ws.receive_text.return_value = '0{"sid":"demo","pingInterval":-1}'
        with self.assertRaises(ConnectionError):
            await self.socket._handshake(ws)

    async def test_connect_close_interrupts_backoff(self):
        attempt = asyncio.Event()

        async def fail():
            attempt.set()
            raise ConnectionError("offline")

        self.socket._connect_once = fail
        runner = asyncio.create_task(self.socket.run_forever())
        await asyncio.wait_for(attempt.wait(), timeout=1)
        self.socket.close()
        await asyncio.wait_for(runner, timeout=0.5)
        self.assertIsNone(self.socket._runner)
        self.socket.on_connect.assert_not_called()
