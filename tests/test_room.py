"""State changes, event ordering, recovery and terminal disconnects."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from nonebot.exception import ActionFailed, NetworkError
from test_adapter_api import response

from nonebot.adapters.drrr.client import BotClient
from nonebot.adapters.drrr.config import BotConfig
from nonebot.adapters.drrr.models import User
from nonebot.adapters.drrr.socket import SocketIOClient


class RoomTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = BotClient(BotConfig(name="Tester", room_id="demo", throttle=0), Mock())
        self.room = self.client.room
        self.room.update_from_json(
            {
                "roomId": "demo",
                "host": "b",
                "users": [
                    {"id": "b", "name": "Tester"},
                    {"id": "a", "name": "Alice", "tripcode": "abc"},
                ],
            }
        )
        self.client.own_user = self.room.users["b"]
        self.client.room_connected = True
        self.client.sio = Mock(spec=SocketIOClient)
        self.client.sio.is_connected.return_value = True
        self.client.http._get = AsyncMock(return_value=response({}))
        self.client.http.join_room = AsyncMock()
        self.events = []
        self.client.message_handler = self.events.append
        self.client._on_sio_connect()

    async def asyncTearDown(self):
        await self.client.stop()

    async def talk(self, kind, **fields):
        await self.client._on_sio_event("new-talk", {"type": kind, **fields})

    async def test_room_profile_deltas_and_room_boundaries(self):
        await self.talk(
            "room-profile",
            profile={
                "theme": "dark",
                "djMode": "false",
                "gameRoom": True,
                "hiddenRoom": True,
                "policy": {"message": True},
                "limit": "7",
            },
        )
        self.assertTrue(self.room.game_room and self.room.hidden_room)
        self.assertEqual(self.room.limit, 7)
        self.assertFalse(self.room.dj_mode)
        self.assertEqual(self.room.theme, "dark")
        await self.talk("room-profile", profile={"roomId": "elsewhere", "users": [], "host": "a"})
        self.assertEqual(self.room.host_id, "b")
        self.assertEqual(set(self.room.users), {"a", "b"})
        self.assertEqual(len(self.events), 1)
        await self.talk("new-description", description="new")
        self.assertEqual(self.room.description, "new")
        await self.talk("room-profile", profile={"users": []})
        self.assertFalse(self.room.users)
        self.client.http._get.assert_not_awaited()

    async def test_event_identity_is_stable_for_numeric_and_string_ids(self):
        await self.talk("message", id=7, message="incoming")
        await self.talk("message", id="7", message="incoming")
        self.assertEqual(len(self.events), 1)

    async def test_member_deltas_and_incomplete_user_refresh(self):
        await self.talk(
            "user-profile",
            **{
                "+": {"id": 7, "name": "New"},
                "set": [
                    {"id": "a", "icon": "blue"},
                    {"id": "b", "alive": True},
                ],
            },
        )
        self.assertEqual(self.room.users["a"].tc, "abc")
        self.assertTrue(self.client.own_user.alive)
        await self.talk("user-profile", **{"-": 7, "set": {"id": "a", "name": "Changed"}})
        self.assertNotIn("7", self.room.users)
        self.assertNotEqual(self.room.users["a"].tc, "abc")
        self.client.http._get.assert_not_awaited()
        self.client.http._get.return_value = response(
            {
                "roomId": "demo",
                "users": [{"id": "b", "name": "Tester"}, {"id": 9, "name": "Pat"}],
            }
        )
        await self.talk("user-profile", set={"id": 9, "alive": True})
        self.client.http._get.assert_awaited_once()
        self.assertEqual(set(self.room.users), {"9", "b"})

    async def test_music_game_flags_and_moderation(self):
        music = {"name": "sample", "thumbnailURL": "cover", "info": {"artist": "demo"}}
        await self.talk("music", music=music)
        self.assertEqual(self.room.music_np, music)
        self.assertEqual(self.events[-1].thumbnail_url, "cover")
        await self.talk("playlist-add", playlist={"id": "p"}, music=music)
        self.assertEqual(self.room.playlist, {"id": "p"})
        await self.talk("player", to="a", player=True)
        self.assertTrue(self.room.users["a"].player)
        await self.talk("alive", to="all", alive="true")
        self.assertTrue(all(user.alive for user in self.room.users.values()))
        await self.talk("alive", to={"id": "a"}, alive="false")
        self.assertFalse(self.room.users["a"].alive)
        await self.talk("game_default", key="player", value=False)
        self.assertEqual(self.room.game_defaults, {"player": False})
        await self.talk("ban", to="a")
        self.assertEqual(self.room.banned_ids, {"a"})
        self.assertNotIn("a", self.room.users)
        await self.talk("unban", to="a")
        self.assertFalse(self.room.banned_ids)
        await self.talk("system", reason="history_marker", time=5)
        self.assertEqual(self.room.history_since, 5)
        self.client.http._get.assert_not_awaited()

    async def test_second_break_mid_rewind_keeps_buffered_events_offline(self):
        await self.client._on_sio_disconnect()
        self.client._on_sio_connect()
        await self.talk("message", id="live", time=4)
        await self.client._on_sio_disconnect()
        self.assertFalse(self.events)
        self.client._on_sio_connect()
        await self.client._on_sio_event(
            "rewind",
            {
                "talks": [
                    {"type": "message", "id": "history", "time": 3},
                    {"type": "message", "id": "live", "time": 4},
                ]
            },
        )
        await self.client._on_sio_event("rewind-done", {"now": 5})
        self.assertEqual([event.id for event in self.events], ["history", "live"])
        self.assertFalse(self.client._buffered)
        self.assertIsNone(self.client._recovery)

    async def test_existing_room_restored_once_without_a_second_join(self):
        self.client.http._get.side_effect = [
            response({"roomId": "demo", "users": [{"id": "b", "name": "Tester"}]}),
            response({"profile": {"id": "b"}}),
        ]
        blocked = asyncio.Event()
        release = asyncio.Event()

        async def pause(delay):
            blocked.set()
            await release.wait()

        with patch("nonebot.adapters.drrr.client.asyncio.sleep", new=pause):
            await self.client._on_sio_event("not-in-any-room", {})
            task = self.client._rejoining
            await asyncio.wait_for(blocked.wait(), timeout=1)
            await self.client._on_sio_event("not-in-any-room", {})
            release.set()
            await task
        self.assertTrue(self.client.room_connected)
        self.assertEqual(self.client.own_user.id, "b")
        self.client.http.join_room.assert_not_awaited()

    async def test_self_leave_without_reason_restores_from_lobby_once(self):
        transitions = []
        self.client.connection_handler = transitions.append
        self.client.http._get.side_effect = [
            response({"roomId": ""}),
            response({"profile": {"id": "new"}}),
        ]

        async def join(room_id, room):
            self.assertEqual(room_id, "demo")
            return room.update_from_json(
                {"roomId": room_id, "users": [{"id": "new", "name": "Tester"}]}
            )

        self.client.http.join_room.side_effect = join
        with patch("nonebot.adapters.drrr.client.asyncio.sleep", new_callable=AsyncMock) as wait:
            await self.talk("leave", id="self", user="b")
            self.assertFalse(self.client._online)
            await self.client._on_sio_event("leave", None)
            await self.client._on_sio_event("not-in-any-room", {})
            await self.client._rejoining
        wait.assert_awaited_once_with(3)
        self.assertEqual(transitions, [False, True])
        self.client.http.join_room.assert_awaited_once()
        self.assertEqual(self.client.own_user.id, "new")
        self.assertFalse(self.events)
        self.client.sio.close.assert_not_called()

    async def test_leave_sources_restore_only_after_a_valid_snapshot(self):
        for source in ("new-talk", "leave", "reload"):
            with self.subTest(source=source):
                self.client.http._get.side_effect = [
                    *([response([])] if source == "reload" else []),
                    response({}, 503),
                    response({"roomId": "demo", "users": [{"id": "b", "name": "Tester"}]}),
                    response({"profile": {"id": "b"}}),
                ]
                with patch(
                    "nonebot.adapters.drrr.client.asyncio.sleep", new_callable=AsyncMock
                ) as wait:
                    if source == "new-talk":
                        await self.talk("leave", user="b", reason="timeout")
                    else:
                        await self.client._on_sio_event(source, {})
                    await self.client._rejoining
                self.assertEqual([c.args[0] for c in wait.await_args_list], [3, 6])
                self.assertTrue(self.client._online)
                self.assertEqual(self.client.own_user.id, "b")
                self.client.http.join_room.assert_not_awaited()
                self.client.sio.close.assert_not_called()

    async def test_unexplained_leave_can_be_terminal(self):
        self.client.config = self.client.config.model_copy(
            update={"rejoin_on_unexplained_leave": False}
        )
        await self.talk("leave", user="b")
        self.assertIsNone(self.client._rejoining)
        self.client.sio.close.assert_called_once()

    async def test_ban_interrupts_active_snapshot_and_does_not_wait_for_replay(self):
        reading = asyncio.Event()

        async def read(room):
            reading.set()
            await asyncio.Event().wait()

        self.client.http.update_room_state = read
        with patch("nonebot.adapters.drrr.client.asyncio.sleep", new_callable=AsyncMock):
            await self.talk("leave", user="b")
            await asyncio.wait_for(reading.wait(), timeout=1)
        self.client._begin_recovery()
        await asyncio.wait_for(self.talk("ban", to="b"), timeout=1)
        with self.assertRaises(asyncio.CancelledError):
            await self.client._rejoining
        self.client.http.join_room.assert_not_awaited()
        self.client.sio.close.assert_called_once()
        self.assertTrue(self.client._leaving)

    async def test_explicit_leave_terminates_pending_recovery(self):
        await self.client._on_sio_event("leave", {"reason": "ping timeout"})
        await self.talk("leave", user="b", reason="leave")
        with self.assertRaises(asyncio.CancelledError):
            await self.client._rejoining
        self.client.http._get.assert_not_awaited()
        self.client.sio.close.assert_called_once()

    async def test_recovery_never_joins_over_a_different_room(self):
        self.client.http._get.return_value = response({"roomId": "other"})
        with patch("nonebot.adapters.drrr.client.asyncio.sleep", new_callable=AsyncMock):
            await self.client._on_sio_event("leave", None)
            await self.client._rejoining
        self.assertFalse(self.client._online)
        self.client.http.join_room.assert_not_awaited()
        self.client.sio.close.assert_called_once()

    async def test_recovery_has_a_retry_limit(self):
        self.client.http._get.return_value = response({}, 503)
        with patch("nonebot.adapters.drrr.client.asyncio.sleep", new_callable=AsyncMock) as wait:
            await self.client._on_sio_event("leave", {"reason": "timeout"})
            await self.client._rejoining
        self.assertEqual([c.args[0] for c in wait.await_args_list], [3, 6, 12, 24, 48, 60])
        self.client.http.join_room.assert_not_awaited()
        self.client.sio.close.assert_called_once()
        self.assertFalse(self.client.room_connected)

    async def test_self_leave_talk_during_manual_leave_stops_even_if_http_fails(self):
        async def leave(form):
            await self.talk("leave", user="b")
            return False

        self.client.http.send_post = leave
        with self.assertRaises(ActionFailed):
            await self.client.send_forms([{"leave": "leave"}])
        self.client.sio.close.assert_called_once()
        self.assertIsNone(self.client._rejoining)
        self.assertFalse(self.client.room_connected)

    async def test_snapshot_errors_do_not_trigger_an_unsolicited_join(self):
        self.client.http.login = AsyncMock(return_value=True)
        self.client.http._get.return_value = response({}, 503)
        with self.assertRaises(NetworkError):
            await self.client.start()
        self.client.http.join_room.assert_not_awaited()
        self.client.http._get.return_value = response({"roomId": "unrelated"})
        await self.client._on_sio_event("reload", {})
        self.assertFalse(self.client.room_connected)
        self.assertEqual(self.client.room.room_id, "demo")

    async def test_missing_profile_falls_back_only_to_a_unique_name(self):
        self.client.http._get.side_effect = NetworkError("Drrr", "offline")
        await self.client._load_own_user()
        self.assertEqual(self.client.own_user.id, "b")
        self.room.users["d"] = User("d", "Tester")
        await self.client._load_own_user()
        self.assertIsNone(self.client.own_user)

    async def test_self_kick_stops_automatic_rejoin(self):
        await self.talk("kick", to="b")
        await self.client._on_sio_event("not-in-any-room", {})
        self.assertFalse(self.client.room_connected)
        self.client.http.join_room.assert_not_awaited()
        self.client.sio.close.assert_called_once()

    async def test_leave_event_wins_over_an_unconfirmed_http_result(self):
        async def leave(form):
            await self.client._on_sio_event("leave", {"reason": "leave"})
            return False

        self.client.http.send_post = leave
        with self.assertRaises(ActionFailed):
            await self.client.send_forms([{"leave": "leave"}])
        self.assertTrue(self.client._leaving)
        self.assertFalse(self.client.room_connected)
        self.client.sio.close.assert_called_once()
