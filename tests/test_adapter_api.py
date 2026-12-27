"""Offline contract tests. Only the HTTP and Socket.IO transports are mocked."""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from nonebot.drivers import HTTPClientMixin, Request, Response, WebSocketClientMixin
from nonebot.drivers.aiohttp import Driver as AiohttpDriver
from nonebot.exception import ActionFailed, ApiNotAvailable, NetworkError
from nonebot.log import logger
from pydantic import ValidationError

from nonebot.adapters.drrr import (
    Adapter,
    AdapterConfig,
    Bot,
    BotConfig,
    DrrrEvent,
    DrrrMessageEvent,
    DrrrNoticeEvent,
    DrrrSocketEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
    RoomMessageEvent,
)
from nonebot.adapters.drrr.client import BotClient
from nonebot.adapters.drrr.http import HttpSession
from nonebot.adapters.drrr.models import Message as Talk
from nonebot.adapters.drrr.models import MessageType, Room, UnknownMessage, User
from nonebot.adapters.drrr.parser import Parser
from nonebot.adapters.drrr.socket import NamespaceRejected, SocketIOClient


def response(data, status=200):
    return Response(
        status, content=json.dumps(data).encode(), request=Request("GET", "https://drrr.com/room/")
    )


class AdapterApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        settings = AdapterConfig(drrr_bots=[BotConfig(name="Tester", room_id="demo", throttle=0)])
        self.adapter = Adapter(Mock(spec=AiohttpDriver), settings=settings)
        self.client = BotClient(settings.accounts()[0], self.adapter)
        self.bot = Bot(self.adapter, self.client)
        self.client.room.update_from_json(
            {
                "roomId": "demo",
                "host": "bot",
                "gameRoom": True,
                "users": [{"id": "bot", "name": "Tester"}, {"id": "u", "name": "Player"}],
            }
        )
        self.client.room_connected = True
        self.client.own_user = self.bot.room.users["bot"]
        self.client.connection_handler = lambda active: self.adapter._connection_changed(
            self.bot, active
        )
        self.client.message_handler = lambda msg: self.adapter._dispatch_message(self.bot, msg)
        self.client.socket_event_handler = lambda name, body: self.adapter._dispatch_socket(
            self.bot, name, body
        )
        self.client.sio = Mock(spec=SocketIOClient)
        self.client.sio.is_connected.return_value = True
        self.client.http._post = AsyncMock(return_value=response({"success": True}))
        self.client.http._get = AsyncMock(return_value=response({"ok": True}))
        self.client._on_sio_connect()
        self.bot.handle_event = AsyncMock()

    async def asyncTearDown(self):
        await self.bot._close_events(graceful=False)
        await self.client.stop()
        self.assertFalse(self.adapter.bots)

    def forms(self):
        return [call.kwargs["data"] for call in self.client.http._post.await_args_list]

    async def talk(self, **fields):
        data = {"type": "message", "from": "u", "message": "hello", **fields}
        await self.client._on_sio_event("new-talk", data)
        await asyncio.gather(*self.bot._events)
        return self.bot.handle_event.await_args.args[0]

    async def test_room_actions_produce_drrr_forms(self):
        cases = [
            ("send_message", {"message": "hello"}, {"message": "hello"}),
            ("send_dm", {"message": "dm", "to": "u"}, {"message": "dm", "to": "u"}),
            (
                "send_url",
                {"url": "https://example.org"},
                {"message": "", "url": "https://example.org"},
            ),
            ("send_dm_url", {"url": "url", "to": "u"}, {"message": "", "url": "url", "to": "u"}),
            ("whisper", {"message": "quiet"}, {"message": "quiet", "loudness": 3}),
            ("me", {"message": "waves"}, {"message": "/me waves"}),
            ("mention", {"to": "u", "message": "hi"}, {"message": "@Player hi", "mention": "u"}),
            (
                "music",
                {"name": "clip", "url": "url"},
                {"music": "music", "name": "clip", "url": "url"},
            ),
            ("music_skip", {}, {"message": "/skip"}),
            ("title", {"name": "title"}, {"room_name": "title"}),
            ("description", {"description": ""}, {"room_description": ""}),
            ("chown", {"receiver": "u"}, {"new_host": "u"}),
            ("kick", {"receiver": "u"}, {"kick": "u"}),
            ("ban", {"receiver": "u"}, {"ban": "u"}),
            ("unban", {"receiver": "u"}, {"unban": "u"}),
            ("room_theme", {"theme": "dark"}, {"theme": "dark"}),
            ("room_limit", {"limit": 8}, {"room_limit": "8"}),
            ("toggle_knock_limit", {"enabled": True}, {"knock_limit": "true"}),
            ("toggle_dj_mode", {"enabled": False}, {"dj_mode": "false"}),
            ("toggle_music_full_mode", {}, {"music_full_mode": "true"}),
            (
                "set_game_state",
                {"receiver": "u", "key": "player", "enabled": True},
                {"to": "u", "player": "true"},
            ),
            (
                "set_game_default",
                {"key": "alive", "enabled": False},
                {"default[key]": "alive", "default[value]": "false"},
            ),
            ("hide_earlier_messages", {"confirmed": True}, {"history_marker": 1}),
            (
                "post_legacy",
                {"data": {"message": "ok"}, "loudness": 3},
                {"message": "ok", "loudness": 3},
            ),
            ("leave_room", {}, {"leave": "leave"}),
        ]
        for api, args, expected in cases:
            with self.subTest(api=api):
                result = await self.bot.call_api(api, **args)
                self.assertEqual(result, {"api": api, "ok": True, "parts": 1})
                self.assertEqual(self.forms()[-1], expected)
        self.assertFalse(self.client.room_connected)

    async def test_normal_dm_reply_and_no_fallback(self):
        event = await self.talk(secret=True, to="bot")
        self.assertIsInstance(event, PrivateMessageEvent)
        self.assertTrue(event.is_tome())
        self.assertNotIn("hello", event.get_log_string())
        await self.bot.send(event, "reply")
        self.assertEqual(self.forms(), [{"message": "reply", "to": "u"}])
        missing = await self.talk(**{"from": None, "secret": True})
        with self.assertRaises(ValueError):
            await self.bot.send(missing, "private")
        with self.assertRaises(ValueError):
            await self.bot.send(event, "private", to="")
        self.assertEqual(len(self.forms()), 1)

    async def test_action_and_ambiguous_arguments_never_leak_a_private_reply(self):
        private = await self.talk(type="me", content="quiet", to="bot")
        self.assertIsInstance(private, PrivateMessageEvent)
        self.assertEqual(private.message_text, "quiet")
        await self.bot.send(private, "done")
        public = await self.talk(type="me", content="waves")
        await self.bot.send(public, "for you", private=True)
        with self.assertRaises(ValueError):
            await self.bot.call_api("send_message", to="u", message="private")
        with self.assertRaises(TypeError):
            await self.bot.send(public, "private", private="yes")
        with self.assertRaises(ValueError):
            await self.bot.send(private.model_copy(update={"self_id": "OtherBot"}), "reply")
        with self.assertRaises(ValueError):
            await self.bot.send(private.model_copy(update={"room_id": "other-room"}), "reply")
        self.assertEqual(
            self.forms(),
            [
                {"to": "u", "message": "done"},
                {"to": "u", "message": "for you"},
            ],
        )

    async def test_multipart_private_links_remain_private(self):
        event = await self.talk(to="bot", url="https://example.org")
        self.assertEqual(event.get_message()["url", 0].data["url"], "https://example.org")
        self.assertEqual(event.get_plaintext(), "hello")
        result = await self.bot.send(event, Message("界" * 141) + MessageSegment.url("url"))
        self.assertEqual(result["parts"], 2)
        self.assertEqual(
            self.forms(),
            [
                {"message": "界" * 140, "to": "u"},
                {"message": "界", "to": "u", "url": "url"},
            ],
        )

    async def test_public_reply_mention_and_quiet(self):
        event = await self.talk(mention="bot", message="@Tester hi", loudness=3)
        self.assertIsInstance(event, RoomMessageEvent)
        self.assertEqual(event.loudness, 3)
        self.assertTrue(event.is_tome())
        self.assertEqual(event.original_message[0].type, "mention")
        self.assertEqual(str(event.original_message), "@Tester hi")
        self.assertEqual(event.get_plaintext(), "hi")
        await self.bot.send(event, "plain")
        await self.bot.send(event, MessageSegment.at("u") + "hello")
        await self.bot.whisper("quiet")
        self.assertEqual(
            self.forms(),
            [
                {"message": "plain"},
                {"message": "@Player hello", "mention": "u"},
                {"message": "quiet", "loudness": 3},
            ],
        )
        self.assertFalse((await self.talk(message="@Tester2 hi")).is_tome())

    async def test_only_leading_self_mentions_are_removed_for_commands(self):
        for fields in ({"mention": "bot"}, {}):
            event = await self.talk(message="@Tester， /nbping", **fields)
            self.assertEqual(event.get_plaintext(), "/nbping")
            self.assertTrue(event.is_tome())
            self.assertEqual(str(event.original_message), "@Tester， /nbping")
        other = await self.talk(message="@Player /nbping", mention="u")
        self.assertFalse(other.is_tome())
        self.assertEqual(other.get_message()[0].type, "mention")
        self.assertEqual(
            (await self.talk(message="@Tester", mention="bot")).get_message()[0].type, "text"
        )

    async def test_dm_unknown_user_id_survives_cold_cache(self):
        event = await self.talk(**{"from": "new", "secret": True})
        await self.bot.send(event, "ok")
        self.assertEqual(self.forms(), [{"message": "ok", "to": "new"}])

    async def test_action_prefix_and_order(self):
        await asyncio.gather(self.bot.me("a" * 137), self.bot.send_message("next"))
        self.assertEqual(
            [form["message"] for form in self.forms()], ["/me " + "a" * 136, "/me a", "next"]
        )

    async def test_rejected_send_stops_further_parts(self):
        self.client.http._post.return_value = response({"error": "rejected"})
        with self.assertRaises(ActionFailed):
            await self.bot.send_message("a" * 300)
        self.assertEqual(len(self.forms()), 1)
        self.client.http._post.return_value = response({}, 403)
        with self.assertRaises(ActionFailed):
            await self.bot.leave_room()
        self.assertFalse(self.client._leaving)

    async def test_recovery_replays_before_live_messages_once(self):
        self.client.history.mark_joined(10)
        await self.client._on_sio_disconnect()
        with self.assertRaises(NetworkError):
            await self.bot.send_message("offline")
        self.client._on_sio_connect()
        await self.talk(id="live", time=14)
        await self.client._on_sio_event(
            "rewind",
            {
                "talks": [
                    {"type": "message", "id": "old", "time": 2},
                    {"type": "message", "id": "first", "time": 11},
                    {"type": "message", "id": "first", "time": 11},
                    {"type": "message", "id": "self", "from": "bot", "time": 12},
                    {"type": "message", "id": "other-room", "roomId": "wrong", "time": 13},
                ]
            },
        )
        await self.client._on_sio_event("rewind-done", {"now": 15})
        await asyncio.gather(*self.bot._events)
        events = [c.args[0] for c in self.bot.handle_event.await_args_list]
        self.assertEqual(
            [e.message_id for e in events if isinstance(e, DrrrMessageEvent)], ["first", "live"]
        )
        self.assertEqual(self.forms(), [])
        self.assertEqual(self.adapter.driver._bot_connect.call_count, 2)

    async def test_member_lookup_accepts_a_tripcode_to_disambiguate_names(self):
        self.bot.room.users["v"] = User("v", "Player", tc="other")
        self.assertEqual(self.bot.find_user(name="Player"), "u")
        self.assertEqual(self.bot.find_user(tc="other"), "v")
        self.assertEqual(await self.bot.call_api("find_user", name="Player", tc="other"), "v")
        self.assertIsNone(self.bot.find_user(name="Tester", tc="other"))
        self.assertIsNone(self.bot.find_user())

    async def test_notices_update_room_before_dispatch(self):
        event = await self.talk(type="join", user={"id": "v", "name": "Visitor"})
        self.assertIsInstance(event, DrrrNoticeEvent)
        self.assertEqual(self.bot.find_user(name="Visitor"), "v")
        self.assertEqual(await self.bot.call_api("find_user", name="Visitor"), "v")
        with self.assertRaises(ValueError):
            event.get_message()
        await self.talk(type="music", music={"name": "clip"})
        self.assertEqual(self.bot.room.music_np["name"], "clip")
        await self.talk(type="new-host", user="v")
        self.assertEqual(self.bot.room.host_id, "v")
        await self.talk(type="leave", user="v")
        self.assertNotIn("v", self.bot.room.users)

    async def test_validation_and_permissions(self):
        with self.assertRaises(TypeError):
            await self.bot.call_api("toggle_dj_mode", enabled="false")
        with self.assertRaises(ValueError):
            await self.bot.room_limit(True)
        with self.assertRaises(PermissionError):
            await self.bot.hide_earlier_messages()
        self.bot.room.host_id = "u"
        with self.assertRaises(PermissionError):
            await self.bot.hide_earlier_messages(confirmed=True)
        with self.assertRaises(ApiNotAvailable):
            await self.bot.call_api("unsupported-action")
        self.assertEqual(self.forms(), [])

    async def test_http_and_legacy_reads(self):
        self.assertTrue((await self.bot.get("/lounge?api=json"))["ok"])
        self.assertEqual(
            (await self.bot.post("/room/", data={"message": "ok"}))["data"], {"success": True}
        )
        self.assertTrue((await self.bot.get_lounge_legacy())["ok"])
        self.assertTrue((await self.bot.get_talks_legacy("/json.php"))["ok"])
        await self.bot.share_apple_music("1", "songs", "us", add_to_playlist="later")
        self.assertEqual(
            self.forms()[-1],
            {
                "music": "apple",
                "item_id": "1",
                "type": "songs",
                "store": "us",
                "add-to-playlist": "later",
            },
        )
        for path in (
            "http://drrr.com",
            "https://example.org",
            "//example.org",
            "https://drrr.com:8080",
        ):
            with self.assertRaises(ValueError):
                await self.bot.get(path)
        with self.assertRaises(ValueError):
            await self.bot.get("/", headers={"Host": "example.org"})
        self.assertEqual(self.client.http._get.await_count, 3)

    async def test_socket_responses_are_correlated(self):
        await self.bot.start_netease_login()
        self.client.sio.send_event.assert_awaited_once_with("netease-login", {})
        await self.bot.emit_socket("config", {"x": 1})
        task = asyncio.create_task(
            self.bot.request_socket(
                "request",
                {},
                ["reply"],
                response_match={"id": "x"},
                timeout=2,
            )
        )
        song = asyncio.create_task(self.bot.netease_song_url("7", timeout=2))
        await asyncio.sleep(0)
        await self.client._on_sio_event("reply", {"id": "other"})
        await self.client._on_sio_event("netease-song-failed", {"id": "8"})
        self.assertFalse(task.done())
        self.assertFalse(song.done())
        await self.client._on_sio_event("reply", {"id": "x"})
        await self.client._on_sio_event("netease-song-response", {"id": 7})
        self.assertEqual((await task)["data"], {"id": "x"})
        self.assertEqual((await song)["data"], {"id": 7})
        self.assertFalse(self.client._socket_waiters)

    async def test_timeout_and_disconnect_clean_up_socket_requests(self):
        with self.assertRaises(NetworkError):
            await self.bot.request_socket("test", {}, ["reply"], timeout=0.01)
        self.assertFalse(self.client._socket_waiters)
        task = asyncio.create_task(self.bot.request_socket("test", {}, ["reply"]))
        await asyncio.sleep(0)
        await self.client._on_sio_disconnect()
        with self.assertRaises(NetworkError):
            await task
        self.assertFalse(self.client._socket_waiters)

    async def test_socket_packet_ack_and_first_message(self):
        socket = SocketIOClient(
            Mock(), on_event=self.client._on_sio_event, on_connect=Mock(), on_disconnect=AsyncMock()
        )
        socket._write = AsyncMock()
        await socket._handle_frame('4212["new-talk",{"type":"message","message":"hi","from":"u"}]')
        await asyncio.gather(*socket._pending)
        await asyncio.gather(*self.bot._events)
        socket._write.assert_awaited_once_with("4312[]")
        self.assertEqual(self.bot.handle_event.await_args.args[0].get_plaintext(), "hi")

    async def test_matcher_waiting_for_a_reply_does_not_block_the_next_event(self):
        started, answered = asyncio.Event(), asyncio.Event()

        async def consume(event):
            if not isinstance(event, DrrrMessageEvent):
                return
            if event.message_id == "1":
                started.set()
                await answered.wait()
            else:
                answered.set()

        self.bot.handle_event.side_effect = consume

        async def exchange():
            await self.client._on_sio_event("new-talk", {"id": "1", "type": "message"})
            await started.wait()
            await self.client._on_sio_event("new-talk", {"id": "2", "type": "message"})
            await asyncio.gather(*self.bot._events)

        await asyncio.wait_for(exchange(), timeout=1)
        self.assertTrue(answered.is_set())
        self.assertFalse(self.bot._events)

    async def test_no_builtin_commands_or_welcome_messages(self):
        event = await self.talk(message="/stop")
        self.assertEqual(event.get_plaintext(), "/stop")
        self.assertTrue(self.client.room_connected)
        self.assertFalse(self.forms())

    async def test_raw_listener_cannot_redirect_private_reply(self):
        async def process(bot_event):
            if isinstance(bot_event, DrrrSocketEvent):
                bot_event.raw.pop("to", None)
            elif isinstance(bot_event, DrrrMessageEvent):
                await self.bot.send(bot_event, "reply")

        self.bot.handle_event.side_effect = process
        await self.talk(to="bot")
        self.assertEqual(self.forms(), [{"message": "reply", "to": "u"}])

    async def test_no_replay_on_ambiguous_send_failure(self):
        self.client.http._post.side_effect = NetworkError("Drrr", "connection lost")
        with self.assertRaises(NetworkError):
            await self.bot.send_message("one")
        self.assertEqual(len(self.forms()), 1)

    async def test_shutdown_cancels_waiting_matchers(self):
        started = asyncio.Event()

        async def waiting(event):
            started.set()
            await asyncio.Event().wait()

        self.bot.handle_event.side_effect = waiting
        await self.client._on_sio_event("new-talk", {"type": "message", "message": "test"})
        await asyncio.wait_for(started.wait(), timeout=1)
        await self.bot._close_events(graceful=False)
        self.assertFalse(self.bot._events)

    async def test_leave_warning_reaches_nonebot_without_raw_payload(self):
        logs = []
        sink = logger.add(logs.append, format="{message}")
        try:
            await self.client._on_sio_event("leave", {"reason": "do-not-log-this"})
            await asyncio.gather(*self.bot._events)
        finally:
            logger.remove(sink)
        entries = [str(line) for line in logs if "停止重连" in line]
        self.assertEqual(len(entries), 1)
        self.assertIn("Tester", entries[0])
        self.assertIn("demo", entries[0])
        self.assertNotIn("do-not-log-this", entries[0])
        self.assertIsNone(self.client._rejoining)
        self.client.sio.close.assert_called_once()

    async def test_inactive_and_wrong_room_are_ignored(self):
        await self.client._on_sio_event("new-talk", {"roomId": "other", "type": "message"})
        self.bot.handle_event.assert_not_awaited()
        await self.client._on_sio_event("leave", {"reason": "kick"})
        self.assertFalse(self.adapter.bots)
        self.assertFalse(self.client.room_connected)


class AccountLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_socket_return_retries_but_namespace_refusal_stops(self):
        account = BotConfig(name="Tester", room_id="demo")
        adapter = Adapter(Mock(spec=AiohttpDriver), settings=AdapterConfig(drrr_bots=[account]))
        room = response({"roomId": "demo", "users": [{"id": "b", "name": "Tester"}]})
        with (
            patch.object(HttpSession, "login", return_value=True),
            patch.object(HttpSession, "_get", return_value=room),
            patch.object(
                BotClient, "_connect_sio", side_effect=[None, NamespaceRejected("refused")]
            ) as connect,
            patch("nonebot.adapters.drrr.adapter.asyncio.sleep", new_callable=AsyncMock) as wait,
        ):
            await adapter._run(account)
        self.assertEqual(connect.await_count, 2)
        wait.assert_awaited_once_with(3)
        self.assertFalse(adapter.bots)


class SettingsTests(unittest.TestCase):
    def test_missing_driver_capabilities_fail_at_registration(self):
        for spec, missing in (
            (HTTPClientMixin, "WebSocketClientMixin"),
            (WebSocketClientMixin, "HTTPClientMixin"),
            (object, "HTTPClientMixin, WebSocketClientMixin"),
        ):
            with self.subTest(spec=spec):
                with self.assertRaisesRegex(RuntimeError, missing):
                    Adapter(Mock(spec=spec), settings=AdapterConfig())

    def test_room_link_and_hidden_tripcode(self):
        config = BotConfig(
            name="Bot", room_id="https://drrr.com/room/?id=abc123", tripcode="fixture"
        )
        self.assertEqual(config.room_id, "abc123")
        self.assertEqual(config.keepalive_interval, 0)
        self.assertNotIn("fixture", repr(config))
        self.assertNotIn("fixture", config.model_dump_json())

    def test_invalid_settings_fail_before_login(self):
        for bad in ("", "YOUR_ROOM_ID", "https://example.org/room/?id=demo", "../demo"):
            with self.assertRaises(ValidationError):
                BotConfig(name="Bot", room_id=bad)
        with self.assertRaises(ValidationError):
            AdapterConfig(drrr_bots=[{"name": "X", "room_id": "a"}, {"name": "x", "room_id": "b"}])
        with self.assertRaises(ValidationError):
            AdapterConfig(drrr_config_path="config.txt", drrr_bots=[{"name": "X", "room_id": "a"}])

    def test_legacy_config_is_explicit_and_connection_only(self):
        settings = AdapterConfig(drrr_config_path="config.txt")
        with patch.object(
            Path, "read_text", return_value="name=test\nroomID=demo\nqps=1.2\nmods=ignored"
        ):
            (account,) = settings.accounts()
        self.assertEqual(account.request_interval, 1.2)
        self.assertNotIn("mods", account.model_dump())
        self.assertEqual(AdapterConfig().accounts(), [])


class EventCoverageTests(unittest.TestCase):
    def test_every_known_message_type_is_routed_and_named(self):
        message_kinds = {
            MessageType.MESSAGE,
            MessageType.ME,
            MessageType.DM,
            MessageType.URL,
            MessageType.DM_URL,
        }
        notice_kinds = {
            MessageType.JOIN,
            MessageType.LEAVE,
            MessageType.MUSIC,
            MessageType.NEW_HOST,
            MessageType.KICK,
            MessageType.BAN,
            MessageType.UNBAN,
            MessageType.ROOM_PROFILE,
            MessageType.USER_PROFILE,
            MessageType.NEW_DESCRIPTION,
            MessageType.PLAYLIST,
            MessageType.PLAYLIST_ADD,
            MessageType.KNOCK,
            MessageType.ROLL,
            MessageType.PLAYER,
            MessageType.ALIVE,
            MessageType.GAME_DEFAULT,
            MessageType.CENSOR,
        }
        for kind in MessageType:
            with self.subTest(kind=kind.value):
                raw = Talk(type=kind, sender=User("u1", "tester"))
                event = DrrrEvent.from_message(raw, room_id="room")
                expected = (
                    "message"
                    if kind in message_kinds
                    else "notice"
                    if kind in notice_kinds
                    else "meta_event"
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
        event = DrrrEvent.from_message(parsed, room_id="room")
        self.assertEqual(event.event_type, "meta_event")
        self.assertEqual(event.event_name, "future-event")
        self.assertEqual(
            event.raw,
            {"id": "new", "time": 10, "type": "future-event", "message": "kept", "extra": 9},
        )

    def test_socket_events_keep_their_name_and_raw_payload(self):
        payload = {"now": 123, "talks": [{"type": "message"}]}
        event = DrrrSocketEvent.from_socket("rewind", payload, room_id="room")
        self.assertEqual(event.event_type, "meta_event")
        self.assertEqual(event.event_name, "rewind")
        self.assertIs(event.raw, payload)
