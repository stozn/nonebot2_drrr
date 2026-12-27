"""NoneBot lifecycle, event conversion and API dispatch."""

from __future__ import annotations

import asyncio
import time
from functools import partial
from typing import Any

from nonebot.drivers import Driver, HTTPClientMixin, WebSocketClientMixin
from nonebot.exception import NetworkError

from nonebot.adapters import Adapter as BaseAdapter
from nonebot.adapters import Bot as BaseBot

from . import api as actions
from .bot import Bot
from .client import BotClient
from .config import AdapterConfig, BotConfig
from .event import DrrrEvent, DrrrSocketEvent
from .http import RoomUnavailable
from .log import log
from .models import Message as Talk
from .socket import NamespaceRejected


class Adapter(BaseAdapter):
    @classmethod
    def get_name(cls) -> str:
        return "Drrr"

    def __init__(self, driver: Driver, *, settings: AdapterConfig | None = None, **kwargs: Any):
        super().__init__(driver, **kwargs)
        missing = []
        if not isinstance(driver, HTTPClientMixin):
            missing.append("HTTPClientMixin")
        if not isinstance(driver, WebSocketClientMixin):
            missing.append("WebSocketClientMixin")
        if missing:
            raise RuntimeError(
                f"Drrr requires {', '.join(missing)}. Install aiohttp and "
                "use DRIVER=~aiohttp or DRIVER=~fastapi+~aiohttp."
            )
        self.settings = settings or AdapterConfig.from_nonebot()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stopping = False
        driver.on_startup(self.startup)
        driver.on_shutdown(self.shutdown)

    async def startup(self) -> None:
        if self._tasks:
            return
        self._stopping = False
        accounts = self.settings.accounts()
        if not accounts:
            log("WARNING", "No accounts. Configure DRRR_BOTS or DRRR_CONFIG_PATH.")
        for account in accounts:
            self._tasks[account.name] = asyncio.create_task(
                self._run(account), name=f"drrr:{account.name}"
            )

    async def shutdown(self) -> None:
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        for bot in list(self.bots.values()):
            self.bot_disconnect(bot)

    async def _run(self, account: BotConfig) -> None:
        delay = 3
        while not self._stopping:
            started = time.monotonic()
            try:
                await self._connect(account)
                log("INFO", "%s stopped in room %s", account.name, account.room_id)
                return
            except (RoomUnavailable, NamespaceRejected) as exc:
                log("WARNING", "Room %s unavailable (%s)", account.room_id, exc)
                return
            except (TimeoutError, NetworkError, OSError) as exc:
                if time.monotonic() - started > 300:
                    delay = 3
                log(
                    "WARNING",
                    "%s lost connection (%s), retrying in %ss",
                    account.name,
                    type(exc).__name__,
                    delay,
                )
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)
            except Exception as exc:
                log("ERROR", "Client %s stopped unexpectedly", account.name, exception=exc)
                return

    async def _connect(self, account: BotConfig) -> None:
        client = BotClient(account, self)
        bot = Bot(self, client)
        client.connection_handler = partial(self._connection_changed, bot)
        client.message_handler = partial(self._dispatch_message, bot)
        client.socket_event_handler = partial(self._dispatch_socket, bot)
        try:
            await client.start()
        finally:
            # Stop producers before draining event tasks, even if the last
            # transport callback was still awaiting a room snapshot.
            client.message_handler = None
            client.socket_event_handler = None
            client.connection_handler = None
            self._connection_changed(bot, False)
            try:
                await bot._close_events(graceful=not self._stopping)
            finally:
                await client.stop()

    def _connection_changed(self, bot: Bot, connected: bool) -> None:
        current = self.bots.get(bot.self_id)
        if connected and not self._stopping and current is None:
            self.bot_connect(bot)
        elif not connected and current is bot:
            self.bot_disconnect(bot)

    def _dispatch_message(self, bot: Bot, message: Talk) -> None:
        client = bot.client
        bot._publish(
            DrrrEvent.from_message(
                message,
                room_id=client.room_id,
                bot_name=bot.self_id,
                room=client.room,
                bot_id=client.own_user.id if client.own_user else "",
            )
        )

    def _dispatch_socket(self, bot: Bot, name: str, payload: Any) -> None:
        bot._publish(
            DrrrSocketEvent.from_socket(
                name, payload, room_id=bot.client.room_id, self_id=bot.self_id
            )
        )

    async def _call_api(self, bot: BaseBot, api: str, **data: Any) -> Any:
        if not isinstance(bot, Bot) or self.bots.get(bot.self_id) is not bot:
            raise NetworkError("Drrr", "This bot is offline")
        try:
            return await actions.call(bot.client, api, data)
        except (TimeoutError, ConnectionError) as exc:
            raise NetworkError("Drrr", f"{api} failed ({type(exc).__name__})") from exc
