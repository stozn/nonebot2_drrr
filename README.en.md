# NoneBot Adapter Drrr

[简体中文](README.md) · **English** · [Download v0.3.0](https://github.com/stozn/nonebot2_drrr/releases/tag/v0.3.0) · [API and event reference](API_COVERAGE.md) · [Example settings](.env.example)

Connect a [Drrr.com](https://drrr.com/) room to [NoneBot2](https://nonebot.dev/docs/advanced/adapter). Handle public messages and DMs with `on_command` and room updates with `on_notice`. Each account has its own connection, member list and rate limits.

The adapter handles login, room membership, messaging and room state. Your plugins define commands and permissions. The adapter sends no welcome or idle messages by default.

## Quick start

### 1. Install

Run this command in the Python environment that runs your bot. It requires **Python 3.11+** and installs NoneBot 2.6 or later in the 2.x series along with the aiohttp client driver dependency.

```sh
python -m pip install "nonebot-adapter-drrr[client] @ https://github.com/stozn/nonebot2_drrr/releases/download/v0.3.0/nonebot_adapter_drrr-0.3.0-py3-none-any.whl"
```

To install from a local checkout, run `python -m pip install ".[client]"` in the repository root.

### 2. Configure an account

Create `.env` in the directory where you start the app. Replace `MyBot` and `YOUR_ROOM_ID` with the bot’s nickname and target room ID.

```dotenv
DRIVER=~aiohttp
DRRR_BOTS='[{"name":"MyBot","room_id":"YOUR_ROOM_ID","tripcode":""}]'
```

`room_id` also accepts a full `https://drrr.com/room/?id=…` URL. For a FastAPI app, set the first line to `DRIVER=~fastapi+~aiohttp`. If you pass a driver to `nonebot.init(driver=...)`, set it there instead. Keep `.env` and `cookies/` out of version control.

### 3. Register and start

Save this as `app.py` next to `.env`. For an existing project, register the adapter after initialization and put handlers in your own plugin.

```python
import nonebot
from nonebot import on_command
from nonebot.adapters.drrr import Adapter, Bot, MessageEvent

nonebot.init()
nonebot.get_driver().register_adapter(Adapter)

ping = on_command("nbping")


@ping.handle()
async def reply(bot: Bot, event: MessageEvent):
    await bot.send(event, "pong")


if __name__ == "__main__":
    nonebot.run()
```

Run `python app.py` and wait for the account to appear in the room. From a **second account**, try `/nbping` or `@MyBot /nbping` in the room. Expect a public `pong`. Send the command by DM and the reply should appear only in the DM. The adapter filters the bot's own chat messages.

## Messages and events

| Task | Example |
| --- | --- |
| Reply in the original conversation | `await bot.send(event, "Got it")` |
| DM the sender | `await bot.send(event, "Private", private=True)` |
| Quiet public text | `await bot.whisper("Quiet")` remains visible to everyone in the room |
| Action text | `await bot.me("waves")` sends a `/me` action |
| Mention a member | `await bot.mention(event.get_user_id(), "Your turn")` |
| Inspect state | `bot.room.name`, `bot.room.users`, `bot.room.host_id`, `bot.room.music_np` |
| Identify a conversation | `event.is_private`, `event.is_tome()`, `event.get_session_id()` |

`MessageEvent.get_message()` removes a leading address to the bot for command matching. `event.original_message` retains the original segments, `event.message_text` holds the incoming text and `event.raw` contains the server data. URLs are separate segments. `get_plaintext()` extracts text only.

```python
from nonebot.adapters.drrr import Message, MessageSegment


async def share_help(bot: Bot, event: MessageEvent):
    link = Message("Documentation") + MessageSegment.url("https://nonebot.dev/")
    await bot.send(event, link)
```

The member list is updated before a join notice is dispatched. Place this example after initialization and before `nonebot.run()`.

```python
from nonebot import on_notice
from nonebot.adapters.drrr import NoticeEvent

changes = on_notice()


@changes.handle()
async def on_join(bot: Bot, event: NoticeEvent):
    if event.get_event_name() == "join":
        print(bot.room.name, event.get_user_id(), len(bot.room.users))
```

See the [35 actions and event categories](API_COVERAGE.md) for moderation, media controls and Socket.IO access. Raw events can contain private messages or history. Keep payloads out of public logs and handle each command through a single listener.

## Architecture

```mermaid
flowchart TB
    Driver["NoneBot driver"] -->|start and stop| Adapter
    subgraph Adapter["Drrr adapter · one Bot per account"]
        Session["HTTP session"] -->|login and snapshot| State["Room and members"]
        Socket["Socket.IO"] -->|replayed and live talks| Parser["Parse, filter, deduplicate"]
        Parser --> State
        State -->|messages and notices| Bot
        Socket -.->|optional raw events| Bot
        Bot -->|call_api| Actions["Validate, split and rate limit"]
        Actions --> Session
        Actions --> Socket
    end
    Session <-->|Request / Response| Driver
    Socket <-->|WebSocket| Driver
    Driver <--> Drrr["drrr.com"]
    Bot -->|Event| Plugin["NoneBot plugins"]
    Plugin -->|send / API| Bot
```

- **Receive.** A bot registers with NoneBot after the connection is ready. On reconnect, the adapter processes replayed talks before buffered live messages. It deduplicates by message ID and filters history from before the bot joined.
- **Dispatch.** The adapter updates room state in order and schedules plugin handlers independently. A handler can wait for a later message without blocking other events.
- **Send.** Text is split into chunks of up to 140 characters. The recipient stays on every private part and the URL goes on the last part. Calls wait for an HTTP response. An ambiguous network failure does not trigger an automatic resend.

## Account settings

`DRRR_BOTS` is a JSON array. Each object connects one account to one room. Account names must be unique regardless of case. You can also set the array as an environment variable of the same name.

```dotenv
DRRR_BOTS='[{"name":"BotA","room_id":"ROOM_A"},{"name":"BotB","room_id":"ROOM_B"}]'
```

| Field in `DRRR_BOTS` | Default | Meaning |
| --- | --- | --- |
| `name` | Required | Drrr nickname and NoneBot `bot.self_id`. See `bot.own_user` for the server-assigned user ID |
| `room_id` | Required | One room ID or link |
| `tripcode` | Empty string | Tripcode input for login |
| `request_interval` | `0.5` | Minimum seconds between HTTP requests per account |
| `throttle` | `1.5` | Minimum seconds between room form submissions |
| `cookie_dir` | `cookies` | Session directory, relative to the working directory |
| `raw_events` | `true` | Also publish `DrrrSocketEvent` through `on_metaevent` |
| `rejoin_on_unexplained_leave` | `true` | Check membership and recover if the server omits the reason for the bot’s departure. Set to `false` to stop instead |
| `keepalive_interval` | `0` | Idle posts are disabled. A positive interval in seconds enables public idle messages |
| `keepalive_message` | `keep` | Text of the quiet `/me` action sent when idle |

## Choose a driver

The [NoneBot driver](https://nonebot.dev/docs/advanced/driver) must support both HTTP and WebSocket clients. Choose one of these settings.

| Use case | `.env` setting |
| --- | --- |
| Drrr client only | `DRIVER=~aiohttp` |
| FastAPI service and Drrr client | `DRIVER=~fastapi+~aiohttp` |
| `nonebot2[httpx,websockets]` installed | `DRIVER=~httpx+~websockets` or `DRIVER=~fastapi+~httpx+~websockets` |

If registration reports a missing `HTTPClientMixin` or `WebSocketClientMixin`, check your driver settings and installed packages. If HTTPX reports `InvalidURL`, check IPv6 entries in `NO_PROXY` or use `~aiohttp`.

## Connection and recovery

The process can keep running when an account is offline. Inspect `nonebot.get_bots()` or use the driver's `on_bot_connect` and `on_bot_disconnect` hooks. Connection logs appear with the `Drrr` prefix via NoneBot’s `logger_wrapper`.

| Signal | Behavior |
| --- | --- |
| Socket.IO `leave` or the bot’s own leave in `new-talk` | Both follow the same rules. Timeouts, disconnects and, by default, missing reasons take the bot offline for a membership check |
| `not-in-any-room` or a refresh showing no room | Coalesce duplicate events. Refresh the original room if still present. Apply to join only from the lobby. Retry failed reads before acting |
| `leave_room()`, an explicit `leave` reason, kick, ban or unrecognized nonempty reason | Stop the account and cancel any pending recovery |
| Missing room, account in a different room or server refusal | Stop the affected account. Other accounts continue running |

Room recovery waits 3, 6, 12, 24, 48 and 60 seconds before successive attempts. After six failed attempts the adapter logs an error and stops the account. Recovery is event-driven and requires no public idle posts. A watchdog that restarts every stopped account can rejoin after an intentional departure or kick.

## Local verification

```sh
python -m pip install -e ".[test]"
python -m unittest discover -s tests -v
```

The [integration test](tests/test_application.py) runs two local connections from WebSocket frames through NoneBot matchers to HTTP replies. It checks public and private chat, quiet text, actions, temporary renaming and restoration, music sharing and skip forms. [API tests](tests/test_adapter_api.py) verify forms, private replies and errors. [Room tests](tests/test_room.py) cover membership updates, recovery and disconnects. [WebSocket tests](tests/test_socket.py) and [HTTP tests](tests/test_http.py) use loopback servers to check the handshake, reconnect cursor, heartbeat, acknowledgements and form encoding. Tests run offline and leave live rooms untouched. Live behavior depends on Drrr's current protocol, account permissions and room settings.
