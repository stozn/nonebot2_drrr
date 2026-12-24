"""Drrr.com NoneBot2 adapter."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from nonebot import get_plugin_config
from nonebot.adapters import Adapter as BaseAdapter
from nonebot.drivers import Driver
from nonebot.log import logger

from bot import BotClient
from core.config import load_config
from models import Message

from .bot import Bot
from .config import AdapterConfig
from .event import DrrrEvent, DrrrMessageEvent, DrrrSocketEvent


class Adapter(BaseAdapter):
    """Connect Drrr's client WebSocket and HTTP API to NoneBot2."""

    def __init__(self, driver: Driver, **kwargs: Any):
        super().__init__(driver, **kwargs)
        self.settings = get_plugin_config(AdapterConfig)
        self.client: BotClient | None = None
        self.bot: Bot | None = None
        self._client_task: asyncio.Task[None] | None = None
        self._connected = False
        self._stopping = False
        driver.on_startup(self.startup)
        driver.on_shutdown(self.shutdown)

    @classmethod
    def get_name(cls) -> str:
        return "Drrr"

    async def startup(self) -> None:
        if self._client_task is not None:
            return

        config = load_config(self.settings.drrr_config_path)
        self.bot = Bot(self, self_id=config.name)
        self._client_task = asyncio.create_task(
            self._run_client(config), name="drrr-client"
        )
        self._client_task.add_done_callback(self._client_task_done)
        logger.info("Drrr adapter started for room {}", config.room_id)

    async def _run_client(self, config: Any) -> None:
        bot = self.bot
        if bot is None:
            raise RuntimeError("Drrr Bot was not created before client startup")
        retry_delay = 3
        while not self._stopping:
            client = BotClient(config=config)
            client.message_handler = (
                lambda message, current=client: self._dispatch_message(
                    current, bot, message
                )
            )
            client.socket_event_handler = (
                lambda name, payload, current=client: self._dispatch_socket_event(
                    current, bot, name, payload
                )
            )
            client.add_connection_listener(self._on_connection_change)
            self.client = client

            started = time.monotonic()
            should_retry = False
            try:
                await client.start()
                should_retry = client.restart_requested
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.opt(exception=exc).error("Drrr client failed")
                should_retry = True
            finally:
                try:
                    await client.stop()
                except Exception as exc:
                    logger.opt(exception=exc).error("Drrr client cleanup failed")
                if self._connected and not self._stopping:
                    self._on_connection_change(False)

            if self._stopping or not should_retry:
                return
            if time.monotonic() - started > 300:
                retry_delay = 3
            logger.warning("Retrying Drrr login in {} seconds", retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 60)

    async def _dispatch_message(
        self, client: BotClient, bot: Bot, message: Message
    ) -> None:
        user = client.own_user
        event = DrrrMessageEvent.from_message(
            message,
            room_id=client.room.room_id or client.room_id,
            bot_id=str(user.id) if user and user.id else "",
            bot_name=client.name,
        )
        await bot.handle_event(event)

    async def _dispatch_socket_event(
        self, client: BotClient, bot: Bot, name: str, payload: Any
    ) -> None:
        event = DrrrSocketEvent.from_socket(
            name, payload, room_id=client.room.room_id or client.room_id
        )
        await bot.handle_event(event)

    def _on_connection_change(self, connected: bool) -> None:
        if self._stopping or self.bot is None:
            return
        if connected and not self._connected:
            self.bot_connect(self.bot)
            self._connected = True
            logger.info("Drrr bot {} connected", self.bot.self_id)
        elif not connected and self._connected:
            self.bot_disconnect(self.bot)
            self._connected = False
            logger.warning("Drrr bot {} disconnected", self.bot.self_id)

    @staticmethod
    def _client_task_done(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.opt(exception=error).error("Drrr client stopped with an error")
        else:
            logger.warning("Drrr client task stopped")

    async def shutdown(self) -> None:
        self._stopping = True
        task = self._client_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._connected and self.bot is not None:
            self.bot_disconnect(self.bot)
            self._connected = False
        logger.info("Drrr adapter stopped")

    async def _call_api(self, bot: Bot, api: str, **data: Any) -> Any:
        client = self.client
        if client is None:
            raise RuntimeError("Drrr adapter is not started")

        if api in {"get", "post"}:
            response = await client.http.request(
                api.upper(),
                str(data.get("path", "/")),
                params=data.get("params"),
                data=data.get("data"),
                json_body=data.get("json_body"),
                headers=data.get("headers"),
                timeout=data.get("timeout"),
            )
            return self._response_payload(response)
        elif api == "post_legacy":
            payload = data.get("data")
            if not isinstance(payload, dict):
                raise TypeError("post_legacy requires a data dictionary")
            ok = await client.http.send_post(payload, data.get("loudness"))
            return {"ok": ok, "api": api}
        elif api == "get_lounge_legacy":
            response = await client.http.request(
                "GET", "/lounge?api=json", timeout=data.get("timeout", 5)
            )
            return self._response_payload(response)
        elif api == "get_talks_legacy":
            response = await client.http.request(
                "GET", str(data["url"]), timeout=data.get("timeout", 4)
            )
            return self._response_payload(response)
        elif api == "share_apple_music":
            payload = {
                "music": "apple",
                "item_id": data["item_id"],
                "type": data["type"],
                "store": data["store"],
            }
            if data.get("add_to_playlist") is not None:
                payload["add-to-playlist"] = data["add_to_playlist"]
            response = await client.http.request("POST", "/room/", data=payload)
            return self._response_payload(response)
        elif api == "start_netease_login":
            client.emit_socket("netease-login", {})
            return {"queued": True, "api": api}
        elif api == "netease_song_url":
            song_id = str(data["song_id"])
            result = await client.socket_request(
                "netease-song",
                {"id": song_id, "level": str(data.get("level", "standard"))},
                {"netease-song-response", "netease-song-failed"},
                timeout=float(data.get("timeout", 10)),
                predicate=lambda event, payload: (
                    event == "netease-song-failed"
                    or not isinstance(payload, dict)
                    or str(payload.get("id", "")) == song_id
                ),
            )
            return {"event": result[0], "data": result[1]}
        elif api == "socket_emit":
            client.emit_socket(str(data["event"]), data.get("data"))
            return {"queued": True, "api": api}
        elif api == "socket_request":
            event_name = str(data["event"])
            response_events = data.get("response_events")
            if not isinstance(response_events, (list, tuple, set, frozenset)):
                raise TypeError("socket_request requires response_events")
            response_match = data.get("response_match")
            request_options: dict[str, Any] = {}
            if response_match is not None:
                if not isinstance(response_match, dict):
                    raise TypeError("response_match must be a dictionary")
                request_options["predicate"] = lambda _event, payload: (
                    isinstance(payload, dict)
                    and all(payload.get(key) == value for key, value in response_match.items())
                )
            result = await client.socket_request(
                event_name,
                data.get("data"),
                {str(name) for name in response_events},
                timeout=float(data.get("timeout", 10)),
                **request_options,
            )
            return {"event": result[0], "data": result[1]}

        if api == "send_message":
            client.send(
                str(data.get("message", "")),
                plain=self._require_bool(data, "plain", default=False),
            )
        elif api == "send_dm":
            client.dm(str(data["to"]), str(data.get("message", "")))
        elif api == "send_url":
            client.send_url(str(data.get("message", "")), str(data["url"]))
        elif api == "send_dm_url":
            client.dm_url(
                str(data["to"]), str(data.get("message", "")), str(data["url"])
            )
        elif api == "whisper":
            client.whisper(str(data.get("message", "")))
        elif api == "mention":
            client.mention(str(data["to"]), str(data.get("message", "")))
        elif api == "me":
            client.me(str(data.get("message", "")))
        elif api == "music":
            client.music(str(data["name"]), str(data["url"]))
        elif api in {"chown", "kick", "ban", "unban"}:
            getattr(client, api)(str(data["receiver"]))
        elif api == "title":
            client.title(str(data["name"]))
        elif api == "description":
            client.desc(str(data["description"]))
        elif api == "leave_room":
            client.leave_room()
        elif api == "music_skip":
            client.music_skip()
        elif api == "room_theme":
            client.room_theme(str(data["theme"]))
        elif api == "toggle_knock_limit":
            client.toggle_knock_limit(self._require_bool(data, "enabled"))
        elif api == "set_game_state":
            client.set_game_state(
                str(data["receiver"]),
                str(data["key"]),
                self._require_bool(data, "enabled"),
            )
        elif api == "set_game_default":
            client.set_game_default(
                str(data["key"]), self._require_bool(data, "enabled")
            )
        elif api == "room_limit":
            limit = data["limit"]
            if type(limit) is not int or limit < 1:
                raise ValueError("room_limit requires a positive integer")
            client.room_limit(limit)
        elif api == "toggle_dj_mode":
            client.toggle_dj_mode(self._require_bool(data, "enabled", default=True))
        elif api == "toggle_music_full_mode":
            client.toggle_music_full_mode(
                self._require_bool(data, "enabled", default=True)
            )
        elif api == "hide_earlier_messages":
            if self._require_bool(data, "confirmed") is not True:
                raise PermissionError("hide_earlier_messages requires confirmed=True")
            client.hide_earlier_messages()
        elif api == "find_user":
            return client.find_user(name=data.get("name"), tc=data.get("tc"))
        else:
            raise ValueError(f"Unsupported Drrr API: {api}")

        return {"queued": True, "api": api}

    @staticmethod
    def _response_payload(response: Any) -> dict[str, Any]:
        content_type = str(response.headers.get("content-type", "")).lower()
        body: Any
        if "json" in content_type:
            try:
                body = response.json()
            except (TypeError, ValueError):
                body = response.text
        else:
            body = response.text
        return {
            "status_code": int(response.status_code),
            "ok": 200 <= int(response.status_code) < 400,
            "url": str(response.url),
            "data": body,
        }

    @staticmethod
    def _require_bool(
        data: dict[str, Any], key: str, *, default: bool | None = None
    ) -> bool:
        value = data.get(key, default)
        if type(value) is not bool:
            raise TypeError(f"{key} must be a boolean")
        return value
