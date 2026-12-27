# NoneBot Adapter Drrr

**简体中文** · [English](README.en.md) · [下载 v0.3.0](https://github.com/stozn/nonebot2_drrr/releases/tag/v0.3.0) · [接口与事件速查](API_COVERAGE.md) · [配置示例](.env.example)

将 [Drrr.com](https://drrr.com/) 房间接入 [NoneBot2](https://nonebot.dev/docs/advanced/adapter)。用 `on_command` 监听公聊和私信，用 `on_notice` 监听房间变化。一个进程可以连接多个账号，每个账号独立维护连接、成员列表和发送间隔。

适配器负责登录、进房、收发消息和维护房间状态。命令和权限由你的插件处理。默认不发送欢迎语或定时消息。

## 快速接入

### 1. 安装

在运行机器人的 Python 环境中执行以下命令。需要 **Python 3.11+**，安装时会一并安装 NoneBot 2.6 及以上的 2.x 版本和 aiohttp 客户端驱动依赖。

```sh
python -m pip install "nonebot-adapter-drrr[client] @ https://github.com/stozn/nonebot2_drrr/releases/download/v0.3.0/nonebot_adapter_drrr-0.3.0-py3-none-any.whl"
```

如果已经下载了本仓库的源码，在仓库根目录运行 `python -m pip install ".[client]"` 即可。

### 2. 配置账号

在启动应用的目录创建 `.env`，将 `MyBot` 和 `YOUR_ROOM_ID` 换成机器人的昵称和目标房间 ID。

```dotenv
DRIVER=~aiohttp
DRRR_BOTS='[{"name":"MyBot","room_id":"YOUR_ROOM_ID","tripcode":""}]'
```

`room_id` 也接受完整的 `https://drrr.com/room/?id=…` 链接。使用 FastAPI 的项目可将第一行设为 `DRIVER=~fastapi+~aiohttp`。如果已在 `nonebot.init(driver=...)` 中指定驱动，请在该处设置。请勿提交 `.env` 和 `cookies/`。

### 3. 注册并启动

将下面的代码保存为与 `.env` 同目录的 `app.py`。已有 NoneBot 项目只需在 `nonebot.init()` 后注册一次 `Adapter`，再把命令处理器放入自己的插件。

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

运行 `python app.py`，等到账号出现在房间里。用另一个账号发送 `/nbping` 或 `@MyBot /nbping`，应收到公聊 `pong`。私信发送同一命令，应只在私信中收到回复。请勿用机器人的账号测试自己，适配器会过滤自己的发言。

## 消息和事件

| 任务 | 用法 |
| --- | --- |
| 按来源回复 | `await bot.send(event, "收到")` |
| 私信当前发言者 | `await bot.send(event, "仅你可见", private=True)` |
| 公开小字 | `await bot.whisper("轻言轻语")`，仍然全房可见 |
| 动作消息 | `await bot.me("挥了挥手")`，使用 `/me` |
| 提及成员 | `await bot.mention(event.get_user_id(), "轮到你了")` |
| 读取房间 | `bot.room.name`、`bot.room.users`、`bot.room.host_id`、`bot.room.music_np` |
| 区分来信 | `event.is_private`、`event.is_tome()`、`event.get_session_id()` |

`MessageEvent.get_message()` 会去掉开头对机器人的称呼，方便命令匹配。`event.original_message` 保留原始消息段，`event.message_text` 是收到的正文，`event.raw` 是服务端数据。URL 是独立的消息段，`get_plaintext()` 只取文本。

```python
from nonebot.adapters.drrr import Message, MessageSegment


async def share_help(bot: Bot, event: MessageEvent):
    link = Message("使用说明") + MessageSegment.url("https://nonebot.dev/")
    await bot.send(event, link)
```

监听进房事件时可以直接从 `bot.room` 读取更新后的成员表。下面的代码放在应用初始化之后、`nonebot.run()` 之前。

```python
from nonebot import on_notice
from nonebot.adapters.drrr import NoticeEvent

changes = on_notice()


@changes.handle()
async def on_join(bot: Bot, event: NoticeEvent):
    if event.get_event_name() == "join":
        print(bot.room.name, event.get_user_id(), len(bot.room.users))
```

收发消息、管理房间、点歌、切歌和原始 Socket.IO 调用详见 [35 个动作及事件分类](API_COVERAGE.md)。原始事件可能包含私信和历史消息，请勿公开记录载荷，也不要和普通消息监听器重复处理同一条命令。

## 架构

```mermaid
flowchart TB
    Driver["NoneBot 驱动"] -->|启动与关闭| Adapter
    subgraph Adapter["Drrr 适配器 · 每个账号一个 Bot"]
        Session["HTTP 会话"] -->|登录与房间快照| State["房间状态与成员表"]
        Socket["Socket.IO"] -->|补发与实时消息| Parser["解析、过滤与去重"]
        Parser --> State
        State -->|消息与通知| Bot
        Socket -.->|可选原始事件| Bot
        Bot -->|call_api| Actions["校验、分段与限速"]
        Actions --> Session
        Actions --> Socket
    end
    Session <-->|Request / Response| Driver
    Socket <-->|WebSocket| Driver
    Driver <--> Drrr["drrr.com"]
    Bot -->|Event| Plugin["NoneBot 插件"]
    Plugin -->|send / API| Bot
```

- **接收**　连接完成后，Bot 才注册到 NoneBot。重连时先处理补发，再处理缓冲中的新消息。按消息 ID 去重，过滤入房前的历史。
- **分发**　按顺序维护房间状态，独立调度插件处理。等待下一条回复的插件不会阻塞后续消息。
- **发送**　普通文本按 140 个字符分段。每段私信都带收件人，链接只附在最后一段。发送接口会等待服务端 HTTP 响应，网络结果不明确时不会自动重发。

## 账号配置

`DRRR_BOTS` 是 JSON 数组，每个对象代表一个账号和一间房。账号名不区分大小写，不能重复。也可以将数组设置为同名环境变量。

```dotenv
DRRR_BOTS='[{"name":"BotA","room_id":"ROOM_A"},{"name":"BotB","room_id":"ROOM_B"}]'
```

| `DRRR_BOTS` 中的字段 | 默认值 | 说明 |
| --- | --- | --- |
| `name` | 必填 | Drrr 昵称，同时作为 NoneBot 的 `bot.self_id`。平台分配的用户 ID 见 `bot.own_user` |
| `room_id` | 必填 | 单个房间的 ID 或链接 |
| `tripcode` | 空字符串 | 登录时使用的 Tripcode 输入 |
| `request_interval` | `0.5` | 同一账号两次 HTTP 请求的最短间隔，单位为秒 |
| `throttle` | `1.5` | 房间表单的最短发送间隔，单位为秒 |
| `cookie_dir` | `cookies` | 账号会话目录，相对路径从进程工作目录计算 |
| `raw_events` | `true` | 通过 `on_metaevent` 额外分发 `DrrrSocketEvent` |
| `rejoin_on_unexplained_leave` | `true` | 自己离房且服务端未提供原因时，先检查状态再尝试恢复。设为 `false` 时停止连接 |
| `keepalive_interval` | `0` | 关闭空闲发言。正整数表示秒数，启用后会在房间公开发言 |
| `keepalive_message` | `keep` | 空闲时用小字发送的 `/me` 动作正文 |

## 选择驱动

适配器需要 [NoneBot 驱动](https://nonebot.dev/docs/advanced/driver) 同时支持 HTTP 和 WebSocket 客户端。根据项目选择一组配置。

| 使用场景 | `.env` 配置 |
| --- | --- |
| 仅连接 Drrr | `DRIVER=~aiohttp` |
| 同时提供 FastAPI 服务 | `DRIVER=~fastapi+~aiohttp` |
| 已安装 `nonebot2[httpx,websockets]` | `DRIVER=~httpx+~websockets` 或 `DRIVER=~fastapi+~httpx+~websockets` |

如果启动时提示缺少 `HTTPClientMixin` 或 `WebSocketClientMixin`，请检查驱动配置和安装环境。使用 HTTPX 时若遇到 `InvalidURL`，可检查 `NO_PROXY` 中的 IPv6 地址格式，或选用 `~aiohttp`。

## 连接与恢复

进程运行中并不代表每个账号都在线。用 `nonebot.get_bots()` 查看已连接的账号，或监听驱动的 `on_bot_connect` 和 `on_bot_disconnect`。适配器通过 NoneBot 的 `logger_wrapper` 输出带 `Drrr` 前缀的连接日志。

| 收到的信号 | 处理方式 |
| --- | --- |
| Socket.IO `leave` 或 `new-talk` 里的自身离房 | 两条路径使用相同规则。超时、连接中断或默认配置下原因缺失时，先下线并检查房间状态 |
| `not-in-any-room` 或刷新时发现账号不在房间 | 合并重复通知。仍在原房则同步状态，回到大厅才申请重进。读取失败时等待下次检查 |
| 调用 `leave_room()`、明确的 `leave` 原因、踢出、封禁或无法识别的非空原因 | 停止重连，取消进行中的恢复 |
| 房间消失、账号在别的房间或服务器拒绝连接 | 停止该账号，其他账号继续运行 |

房间恢复最多尝试六轮，每轮开始前依次等待 3、6、12、24、48、60 秒。耗尽次数后记录错误并停止该账号。恢复由事件触发，无需定时公开发言。不要用循环强制重启已停止的账号，以免在主动离房或被踢后重新进入。

## 本地验证

```sh
python -m pip install -e ".[test]"
python -m unittest discover -s tests -v
```

[集成测试](tests/test_application.py) 用两个本机连接跑通 WebSocket 收帧、NoneBot 命令匹配和 HTTP 回复。它检查公聊、私信、小字、动作、临时改名和恢复、音乐分享及切歌表单。[接口测试](tests/test_adapter_api.py) 核对表单、私信和异常。[房间测试](tests/test_room.py) 检查成员变更、断线恢复和离房。[WebSocket 测试](tests/test_socket.py) 和 [HTTP 测试](tests/test_http.py) 只连接本机临时服务，验证握手、重连游标、心跳、回执和中文表单编码。测试不登录网站，不会更改真实房间。线上可用性取决于 Drrr 当前协议、账号权限和房间设置。
