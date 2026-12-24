"""Coverage for the public NoneBot adapter surface and raw Drrr events."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import nonebot.adapters

PROJECT_DIR = Path(__file__).resolve().parents[1]
ADAPTER_ROOT = str(PROJECT_DIR / "nonebot" / "adapters")
if ADAPTER_ROOT not in nonebot.adapters.__path__:
    nonebot.adapters.__path__.append(ADAPTER_ROOT)

from nonebot.adapters.drrr.adapter import Adapter  # noqa: E402
from nonebot.adapters.drrr.event import DrrrMessageEvent, DrrrSocketEvent  # noqa: E402
from core.parser import Parser  # noqa: E402
from models import Message, MessageType, Room, UnknownMessage, User  # noqa: E402
from net.session import HttpSession  # noqa: E402
from bot import BotClient  # noqa: E402


class FakeResponse:
    status_code = 200
    url = "https://drrr.com/room/?api=json"
    headers = {"content-type": "application/json"}
    text = '{"ok":true}'

    def json(self):
        return {"ok": True}


class AdapterApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Mock()
        self.client.http.request = AsyncMock(return_value=FakeResponse())
        self.client.http.send_post = AsyncMock(return_value=True)
        self.client.socket_request = AsyncMock(
            return_value=("reply", {"ok": True})
        )
        self.adapter = SimpleNamespace(
            client=self.client,
            _require_bool=Adapter._require_bool,
            _response_payload=Adapter._response_payload,
        )

    async def call_api(self, api: str, **data):
        return await Adapter._call_api(self.adapter, None, api, **data)

    async def test_every_room_action_has_an_adapter_route(self):
        routes = [
            ("send_message", {"message": "hello"}, "send"),
            ("send_dm", {"to": "u1", "message": "hello"}, "dm"),
            ("send_url", {"message": "link", "url": "https://drrr.com"}, "send_url"),
            ("send_dm_url", {"to": "u1", "message": "link", "url": "https://drrr.com"}, "dm_url"),
            ("whisper", {"message": "quiet"}, "whisper"),
            ("mention", {"to": "u1", "message": "hi"}, "mention"),
            ("me", {"message": "waves"}, "me"),
            ("music", {"name": "song", "url": "https://example.test/song"}, "music"),
            ("chown", {"receiver": "u1"}, "chown"),
            ("kick", {"receiver": "u1"}, "kick"),
            ("ban", {"receiver": "u1"}, "ban"),
            ("unban", {"receiver": "u1"}, "unban"),
            ("title", {"name": "room"}, "title"),
            ("description", {"description": "about"}, "desc"),
            ("leave_room", {}, "leave_room"),
            ("music_skip", {}, "music_skip"),
            ("room_theme", {"theme": "dark"}, "room_theme"),
            ("toggle_knock_limit", {"enabled": True}, "toggle_knock_limit"),
            ("set_game_state", {"receiver": "u1", "key": "player", "enabled": True}, "set_game_state"),
            ("set_game_default", {"key": "alive", "enabled": False}, "set_game_default"),
            ("room_limit", {"limit": 8}, "room_limit"),
            ("toggle_dj_mode", {"enabled": True}, "toggle_dj_mode"),
            ("toggle_music_full_mode", {"enabled": False}, "toggle_music_full_mode"),
            ("hide_earlier_messages", {"confirmed": True}, "hide_earlier_messages"),
        ]
        for api, data, method in routes:
            with self.subTest(api=api):
                result = await self.call_api(api, **data)
                self.assertEqual(result, {"queued": True, "api": api})
                getattr(self.client, method).assert_called_once()
                getattr(self.client, method).reset_mock()

    async def test_low_level_http_and_frontend_api_routes(self):
        result = await self.call_api("get", path="/room/?api=json", params={"fast": 1})
        self.assertEqual(result["data"], {"ok": True})
        self.client.http.request.assert_awaited_with(
            "GET", "/room/?api=json", params={"fast": 1}, data=None,
            json_body=None, headers=None, timeout=None,
        )

        await self.call_api("post", path="/room/", data={"music": "apple"})
        self.client.http.request.assert_awaited_with(
            "POST", "/room/", params=None, data={"music": "apple"},
            json_body=None, headers=None, timeout=None,
        )

        self.assertEqual(
            await self.call_api("post_legacy", data={"message": "hello"}),
            {"ok": True, "api": "post_legacy"},
        )
        self.client.http.send_post.assert_awaited_with({"message": "hello"}, None)

        await self.call_api("get_lounge_legacy")
        self.client.http.request.assert_awaited_with(
            "GET", "/lounge?api=json", timeout=5
        )
        await self.call_api("get_talks_legacy", url="/json.php?fast=1", timeout=3)
        self.client.http.request.assert_awaited_with(
            "GET", "/json.php?fast=1", timeout=3
        )
        await self.call_api(
            "share_apple_music", item_id="123", type="songs", store="us",
            add_to_playlist="later",
        )
        self.client.http.request.assert_awaited_with(
            "POST", "/room/", data={
                "music": "apple", "item_id": "123", "type": "songs",
                "store": "us", "add-to-playlist": "later",
            },
        )

    async def test_socket_io_routes_cover_emit_and_response_wait(self):
        self.assertEqual(
            await self.call_api("socket_emit", event="config", data={"x": 1}),
            {"queued": True, "api": "socket_emit"},
        )
        self.client.emit_socket.assert_called_once_with("config", {"x": 1})

        result = await self.call_api(
            "socket_request", event="netease-song", data={"id": "1"},
            response_events=["netease-song-response"], timeout=4,
        )
        self.assertEqual(result, {"event": "reply", "data": {"ok": True}})
        self.client.socket_request.assert_awaited_once_with(
            "netease-song", {"id": "1"}, {"netease-song-response"}, timeout=4
        )

        await self.call_api("start_netease_login")
        self.client.emit_socket.assert_called_with("netease-login", {})
        await self.call_api("netease_song_url", song_id="1")
        self.assertEqual(self.client.socket_request.await_count, 2)

    async def test_user_lookup_uses_current_room_state(self):
        self.client.find_user.return_value = "u1"
        result = await self.call_api("find_user", name="tester")
        self.assertEqual(result, "u1")
        self.client.find_user.assert_called_once_with(name="tester", tc=None)

    async def test_bool_and_irreversible_action_inputs_are_checked(self):
        with self.assertRaises(TypeError):
            await self.call_api("toggle_dj_mode", enabled="false")
        with self.assertRaises(ValueError):
            await self.call_api("room_limit", limit=True)
        with self.assertRaises(PermissionError):
            await self.call_api("hide_earlier_messages", confirmed=False)
        with self.assertRaises(ValueError):
            await self.call_api("unsupported-action")

    async def test_low_level_http_cannot_send_the_room_cookie_off_site(self):
        http = object.__new__(HttpSession)
        http._get = AsyncMock(return_value=FakeResponse())
        http._post = AsyncMock(return_value=FakeResponse())
        response = await http.request("GET", "/lounge?api=json", params={"x": 1})
        self.assertEqual(response.status_code, 200)
        http._get.assert_awaited_once_with(
            "https://drrr.com/lounge?api=json", params={"x": 1}
        )
        with self.assertRaises(ValueError):
            await http.request("GET", "https://example.com/steal-cookie")
        with self.assertRaises(ValueError):
            await http.request("DELETE", "/room/")


class EventCoverageTests(unittest.TestCase):
    def test_every_known_message_type_is_routed_and_named(self):
        message_kinds = {
            MessageType.MESSAGE, MessageType.ME, MessageType.DM,
            MessageType.URL, MessageType.DM_URL,
        }
        notice_kinds = {
            MessageType.JOIN, MessageType.LEAVE, MessageType.MUSIC,
            MessageType.NEW_HOST, MessageType.KICK, MessageType.BAN,
            MessageType.UNBAN, MessageType.ROOM_PROFILE, MessageType.USER_PROFILE,
            MessageType.NEW_DESCRIPTION, MessageType.PLAYLIST,
            MessageType.PLAYLIST_ADD, MessageType.KNOCK, MessageType.ROLL,
            MessageType.PLAYER, MessageType.ALIVE, MessageType.GAME_DEFAULT,
            MessageType.CENSOR,
        }
        for kind in MessageType:
            with self.subTest(kind=kind.value):
                raw = Message(type=kind, sender=User("u1", "tester"))
                event = DrrrMessageEvent.from_message(raw, room_id="room")
                expected = (
                    "message" if kind in message_kinds else
                    "notice" if kind in notice_kinds else "meta_event"
                )
                self.assertEqual(event.event_type, expected)
                self.assertEqual(event.event_name, kind.value)
                self.assertIs(event.raw_message, raw)

    def test_unknown_server_message_is_preserved(self):
        parsed = Parser().talk_to_message(
            {"id": "new", "time": 10, "type": "future-event", "message": "kept", "extra": 9},
            Room(),
        )
        self.assertIsInstance(parsed, UnknownMessage)
        event = DrrrMessageEvent.from_message(parsed, room_id="room")
        self.assertEqual(event.event_type, "meta_event")
        self.assertEqual(event.event_name, "future-event")
        self.assertEqual(event.raw, {"id": "new", "time": 10, "type": "future-event", "message": "kept", "extra": 9})

    def test_socket_events_keep_their_name_and_raw_payload(self):
        payload = {"now": 123, "talks": [{"type": "message"}]}
        event = DrrrSocketEvent.from_socket("rewind", payload, room_id="room")
        self.assertEqual(event.event_type, "meta_event")
        self.assertEqual(event.event_name, "rewind")
        self.assertIs(event.raw, payload)


class SocketRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_socket_request_matches_a_specific_reply(self):
        client = object.__new__(BotClient)
        client.sio = SimpleNamespace(is_connected=Mock(return_value=True), send_event=Mock())
        client._socket_waiters = []
        request = asyncio.create_task(
            client.socket_request(
                "netease-song", {"id": "42"}, {"response"}, timeout=1,
                predicate=lambda _event, payload: payload.get("id") == "42",
            )
        )
        await asyncio.sleep(0)
        client._resolve_socket_waiters("response", {"id": "other"})
        self.assertFalse(request.done())
        client._resolve_socket_waiters("response", {"id": "42", "url": "x"})
        self.assertEqual(await request, ("response", {"id": "42", "url": "x"}))
        client.sio.send_event.assert_called_once_with("netease-song", {"id": "42"})


if __name__ == "__main__":
    unittest.main()
