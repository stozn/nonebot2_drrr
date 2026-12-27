"""Run a real NoneBot driver and matchers with an offline Drrr transport."""

import asyncio
import json
import os
import unittest
from functools import partial
from unittest.mock import patch

from test_adapter_api import response
from test_http import receive_form
from websockets.asyncio.server import serve

import nonebot
from nonebot import on_command, on_metaevent, on_notice
from nonebot.adapters.drrr import (
    Adapter,
    Bot,
    DrrrMessageEvent,
    DrrrNoticeEvent,
    DrrrSocketEvent,
)
from nonebot.adapters.drrr.http import HttpSession
from nonebot.adapters.drrr.socket import SocketIOClient


class ApplicationTest(unittest.IsolatedAsyncioTestCase):
    async def test_driver_to_matcher_to_http_and_shutdown(self):
        accounts = [
            {"name": "First", "room_id": "one", "throttle": 0, "request_interval": 0},
            {
                "name": "Second",
                "room_id": "two",
                "throttle": 0,
                "request_interval": 0,
                "raw_events": False,
            },
        ]
        with patch.dict(os.environ, {"DRRR_BOTS": json.dumps(accounts)}):
            nonebot.init(driver="~fastapi+~httpx+~websockets", _env_file=None, log_level="ERROR")
            driver = nonebot.get_driver()
            driver.register_adapter(Adapter)
        adapter = nonebot.get_adapter(Adapter)
        self.assertEqual(len(adapter.settings.accounts()), 2)
        writes = []
        notices = []
        socket_events = []
        both_ready = asyncio.Event()
        connected = {}
        replies_done, notices_done, raw_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
        offline, reconnected = asyncio.Event(), asyncio.Event()
        restored, replied = asyncio.Event(), asyncio.Event()
        in_lobby = False

        @driver.on_bot_connect
        async def on_connect(bot: Bot):
            if bot.self_id == "First" and offline.is_set():
                restored.set()

        @driver.on_bot_disconnect
        async def on_disconnect(bot: Bot):
            if bot.self_id == "First":
                offline.set()

        ping = on_command("nbping")
        actions = on_command("nbactions")
        notice = on_notice()
        raw = on_metaevent()

        @ping.handle()
        async def reply(bot: Bot, event: DrrrMessageEvent):
            await bot.send(event, "pong")

        @actions.handle()
        async def test_actions(bot: Bot):
            # All writes are captured by the loopback HTTP server.
            old_name = bot.room.name
            await bot.whisper("小字")
            await bot.me("挥手")
            await bot.title("temporary")
            try:
                await bot.music("demo", "https://example.invalid/demo.ogg")
                await bot.music_skip()
            finally:
                await bot.title(old_name)

        @notice.handle()
        async def on_change(bot: Bot, event: DrrrNoticeEvent):
            notices.append((bot.self_id, event.get_event_name(), event.get_user_id()))
            notices_done.set()

        @raw.handle()
        async def on_socket(bot: Bot, event: DrrrSocketEvent):
            socket_events.append((bot.self_id, event.socket_name))
            if len(socket_events) == 4:
                raw_done.set()

        async def login(session, tc):
            session.cookies.set("fixture", session.username)
            return True

        async def read(session, url, **kwargs):
            if url.endswith("/json.php?fast=1"):
                if session.username == "First" and in_lobby:
                    return response({"roomId": ""})
                return response(
                    {
                        "roomId": "one" if session.username == "First" else "two",
                        "name": "original",
                        "host": "b",
                        "users": [{"id": "b", "name": session.username}, {"id": "u", "name": "Me"}],
                    }
                )
            if url.endswith("/room/?api=json"):
                return response({"profile": {"id": "b"}})
            raise AssertionError(url)

        async def rejoin(session, room_id, room):
            nonlocal in_lobby
            self.assertTrue(in_lobby)
            self.assertEqual((session.username, room_id), ("First", "one"))
            in_lobby = False
            return await session.update_room_state(room)

        def received(request, headers, body):
            self.assertEqual(request, "POST /room/?ajax=1&api=json HTTP/1.1")
            writes.append((headers["cookie"].removeprefix("fixture="), body))
            if len(writes) == 9:
                replies_done.set()
            if len(writes) == 10:
                replied.set()

        async def serve_socket(ws):
            name = ws.request.headers["Cookie"].removeprefix("fixture=")
            await ws.send('0{"sid":"demo","pingInterval":25000,"pingTimeout":20000}')
            self.assertTrue((await ws.recv()).startswith("40"))
            await ws.send('40{"sid":"ns"}')
            self.assertEqual(json.loads((await ws.recv())[2:])[0], "config")
            if name in connected:
                reconnected.set()
            connected[name] = ws
            if len(connected) == 2:
                both_ready.set()
            await ws.wait_closed()

        async def deliver(name, talk):
            await connected[name].send("42" + json.dumps(["new-talk", talk]))

        submit = HttpSession._post

        async def write(session, url, **kwargs):
            # Redirect only the room POST to the local server. Keep the real
            # driver, form encoding, HTTP status and response handling.
            self.assertEqual(url, "https://drrr.com/room/?ajax=1&api=json")
            return await submit(session, form_url, **kwargs)

        async with (
            serve(serve_socket, "127.0.0.1", 0) as sockets,
            await asyncio.start_server(partial(receive_form, received), "127.0.0.1", 0) as http,
        ):
            socket_url = f"ws://127.0.0.1:{sockets.sockets[0].getsockname()[1]}/conn/"
            form_url = f"http://127.0.0.1:{http.sockets[0].getsockname()[1]}/room/?ajax=1&api=json"
            with (
                patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}),
                patch.object(HttpSession, "login", login),
                patch.object(HttpSession, "_get", read),
                patch.object(HttpSession, "join_room", rejoin),
                patch.object(HttpSession, "_post", write),
                patch(
                    "nonebot.adapters.drrr.client.SocketIOClient",
                    partial(SocketIOClient, url=socket_url),
                ),
            ):
                async with driver._lifespan:
                    await asyncio.wait_for(both_ready.wait(), 8)
                    self.assertEqual(set(nonebot.get_bots()), {"First", "Second"})
                    first, second = nonebot.get_bot("First"), nonebot.get_bot("Second")
                    self.assertEqual(first.room.room_id, "one")
                    self.assertEqual(second.room.room_id, "two")
                    self.assertEqual(writes, [])
                    message = {"type": "message", "id": "1", "from": "u", "message": "/nbping"}
                    await deliver("First", message)
                    await deliver("Second", dict(message, to="b"))
                    await deliver("Second", dict(message, to="b"))
                    await deliver(
                        "First", dict(message, id="3", message="@First /nbping", mention="b")
                    )
                    await deliver(
                        "First",
                        {
                            "type": "join",
                            "id": "2",
                            "user": {"name": "Visitor", "id": "v"},
                        },
                    )
                    await deliver("First", dict(message, id="4", message="/nbactions"))
                    await asyncio.wait_for(
                        asyncio.gather(replies_done.wait(), notices_done.wait(), raw_done.wait()),
                        timeout=8,
                    )
                    await asyncio.gather(*first._events, *second._events)
                    self.assertCountEqual(
                        writes,
                        [
                            ("First", {"message": ["pong"]}),
                            ("Second", {"message": ["pong"], "to": ["u"]}),
                            ("First", {"message": ["pong"]}),
                            ("First", {"message": ["小字"], "loudness": ["3"]}),
                            ("First", {"message": ["/me 挥手"]}),
                            ("First", {"room_name": ["temporary"]}),
                            (
                                "First",
                                {
                                    "music": ["music"],
                                    "name": ["demo"],
                                    "url": ["https://example.invalid/demo.ogg"],
                                },
                            ),
                            ("First", {"message": ["/skip"]}),
                            ("First", {"room_name": ["original"]}),
                        ],
                    )
                    self.assertEqual(
                        [body["room_name"] for _, body in writes if "room_name" in body],
                        [["temporary"], ["original"]],
                    )
                    self.assertEqual(notices, [("First", "join", "v")])
                    self.assertEqual(socket_events, [("First", "new-talk")] * 4)
                    self.assertNotIn("v", second.room.users)
                    # A self leave with no reason used to silently end this account.
                    in_lobby = True
                    await deliver("First", {"type": "leave", "id": "5", "user": "b"})
                    await asyncio.wait_for(offline.wait(), timeout=3)
                    self.assertEqual(set(nonebot.get_bots()), {"Second"})
                    await asyncio.wait_for(restored.wait(), timeout=8)
                    self.assertFalse(in_lobby)
                    self.assertIs(nonebot.get_bot("First"), first)
                    self.assertFalse(adapter._tasks["First"].done())
                    await deliver("First", dict(message, id="6"))
                    await asyncio.wait_for(replied.wait(), timeout=5)
                    self.assertEqual(writes[-1], ("First", {"message": ["pong"]}))
                    offline.clear()
                    await connected["First"].send("41")
                    await asyncio.wait_for(offline.wait(), timeout=3)
                    self.assertEqual(set(nonebot.get_bots()), {"Second"})
                    await asyncio.wait_for(reconnected.wait(), timeout=8)
                    self.assertIs(nonebot.get_bot("First"), first)
        self.assertFalse(nonebot.get_bots())
        self.assertFalse(adapter._tasks)
        self.assertFalse(first._events or second._events)
        self.assertTrue(all(bot.client.sio._closed.is_set() for bot in (first, second)))
