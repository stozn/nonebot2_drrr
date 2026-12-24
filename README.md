# NoneBot2 Drrr Adapter / NoneBot2 Drrr 适配器

**English** · A standalone NoneBot2 adapter for Drrr.com. This repository contains the adapter and the Drrr transport/runtime code it needs. It does not bundle game modules, room-specific plugins, or a complete bot application.

**中文** · 一个独立的 Drrr.com NoneBot2 适配器仓库。仓库只包含适配器及其必需的 Drrr 传输和运行时代码，不包含桌游、房间业务插件或完整机器人应用。

## Overview / 项目简介

The adapter connects Drrr's authenticated HTTP endpoints and Socket.IO room connection to NoneBot2. Incoming talks are parsed into typed Drrr models and dispatched as NoneBot message, notice, or meta events. Raw Socket.IO events are preserved as meta events, including event names and payloads.

适配器把 Drrr 的登录态 HTTP 接口和房间 Socket.IO 连接接入 NoneBot2。收到的消息会解析成带类型的 Drrr 模型，再转换为 NoneBot 消息、通知或元事件；原始 Socket.IO 事件会保留事件名和 payload。

The repository includes BotClient, the HTTP session, the Socket.IO client, and the parser because they implement the Drrr protocol used by the adapter. Bot commands and game behavior belong in the consuming NoneBot application.

仓库保留 BotClient、HTTP 会话、Socket.IO 客户端和消息解析器，因为它们负责适配器所需的 Drrr 协议实现。机器人命令和桌游逻辑应放在使用此适配器的 NoneBot 应用中。

## Architecture / 架构

~~~mermaid
flowchart LR
    Drrr["Drrr.com 房间<br/>Room, HTTP API, Socket.IO"]

    subgraph Adapter["NoneBot2 Drrr Adapter"]
        Driver["NoneBot Driver"]
        Lifecycle["Adapter lifecycle + API router<br/>启动、重连、停止、API 分发"]
        Bot["Drrr Bot facade<br/>send / call_api"]
        Events["DrrrEvent models<br/>message / notice / meta"]
        Matchers["Application matchers<br/>应用侧插件"]
    end

    subgraph Runtime["Drrr protocol runtime"]
        Client["BotClient<br/>room state / throttling"]
        HTTP["HttpSession<br/>curl_cffi / cookies / PoW"]
        SIO["SIoClient<br/>Engine.IO / Socket.IO"]
        Parser["Parser + Drrr models"]
    end

    Driver --> Lifecycle
    Lifecycle --> Client
    Client <--> HTTP
    Client <--> SIO
    HTTP <--> Drrr
    SIO <--> Drrr
    Client --> Parser
    Parser --> Events
    Events --> Matchers
    Matchers --> Bot
    Bot --> Lifecycle
    Lifecycle --> Client
~~~

### Event flow / 事件流

~~~mermaid
sequenceDiagram
    participant Room as Drrr room
    participant SIO as SIoClient
    participant Client as BotClient
    participant Parser as Parser
    participant Adapter as NoneBot adapter
    participant Matcher as Application matcher

    Room->>SIO: new-talk / room event
    SIO->>Client: event name + payload
    Client->>Parser: normalize talk and update room state
    Parser->>Adapter: typed Message
    Adapter->>Matcher: DrrrMessageEvent / DrrrSocketEvent
    Matcher->>Adapter: Bot.send() / Bot.call_api()
    Adapter->>Client: Drrr action
    Client->>Room: authenticated HTTP or Socket.IO
~~~

## Features / 功能

| English | 中文 |
| --- | --- |
| Drrr login, room joining, challenge solving, reconnect, and room-state recovery | Drrr 登录、入房、挑战计算、断线重连和房间状态恢复 |
| Message, DM, URL, room notice, and raw Socket.IO event mapping | 普通消息、私信、链接、房间通知和原始 Socket.IO 事件映射 |
| Public/private replies, quiet text, /me, mentions, music, moderation, and room settings | 公屏/私信回复、小字、/me、提及、音乐、管理操作和房间设置 |
| Generic same-origin HTTP and Socket.IO calls for additional Drrr operations | 同源通用 HTTP 与 Socket.IO 调用，可访问其他 Drrr 操作 |
| Unknown incoming message types retain their original type and payload | 未知消息类型保留原始类型和 payload |
| Global request throttling and queued room sends | 全局请求限速和房间发送队列 |

See [API_COVERAGE.md](API_COVERAGE.md) for the current HTTP, Socket.IO, and event mapping. It records the known bot-facing API surface; Drrr does not publish a stable complete server API specification. Browser Push API subscription creation remains browser-owned.

当前 HTTP、Socket.IO 和事件映射见 [API_COVERAGE.md](API_COVERAGE.md)。该清单覆盖目前识别到的 bot 侧接口；Drrr 没有公开稳定且完整的服务端 API 规范。浏览器 Push API 订阅的创建仍由浏览器负责。

## Install / 安装

Requires Python 3.10 or newer. Install this repository into a NoneBot2 application environment:

需要 Python 3.10 或更新版本。在 NoneBot2 应用的 Python 环境中安装本仓库：

~~~powershell
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e .
~~~

~~~bash
python -m venv .venv
.venv/bin/python -m pip install -e .
~~~

## Configure / 配置

Copy config.example.txt to config.txt, then fill in the Drrr username, tripcode, and room ID. The adapter reads config.txt relative to the process working directory by default. Set NoneBot's drrr_config_path setting to use another path.

将 config.example.txt 复制为 config.txt，填写 Drrr 用户名、Tripcode 和房间 ID。默认从进程工作目录读取 config.txt；需要其他位置时，可通过 NoneBot 配置项 drrr_config_path 指定。

| Key | Description | 含义 |
| --- | --- | --- |
| name | Drrr display name | Drrr 显示名 |
| tc | Tripcode used by the Drrr account | 账号使用的 Tripcode |
| avatar | Drrr avatar name | Drrr 头像名称 |
| roomID | Target room ID | 目标房间 ID |
| throttle | Minimum delay between queued room sends, in seconds | 房间发送队列的最小间隔，单位秒 |
| qps | Minimum delay between HTTP requests, in seconds | HTTP 请求的最小间隔，单位秒 |
| keepalive_interval | Public-room idle keepalive interval; 0 disables it | 公屏静默保活间隔；设为 0 关闭 |
| admin_tc | Comma-separated tripcodes allowed to use /stop | 可使用 /stop 的 Tripcode，逗号分隔 |

The generated cookies/, runtime logs/, local config.txt, and virtual environments are ignored by Git. Do not commit account credentials or session cookies.

Git 会忽略自动生成的 cookies/、运行时 logs/、本地 config.txt 和虚拟环境。不要提交账号凭据或会话 Cookie。

## Register the adapter / 注册适配器

Register Adapter in your NoneBot2 application, then load your own plugins:

在 NoneBot2 应用中注册 Adapter，然后加载你自己的插件：

~~~python
import nonebot
from nonebot.adapters.drrr import Adapter

nonebot.init(driver="~fastapi")
driver = nonebot.get_driver()
driver.register_adapter(Adapter)
nonebot.load_plugins("plugins")
nonebot.run()
~~~

Example matcher / 插件 matcher 示例：

~~~python
from nonebot import on_command
from nonebot.adapters.drrr import Bot, DrrrMessageEvent

ping = on_command("nbping")


@ping.handle()
async def handle_ping(bot: Bot, event: DrrrMessageEvent) -> None:
    await bot.send(event, "pong")
~~~

## Repository layout / 目录结构

~~~text
nonebot/adapters/drrr/   Adapter and event models / 适配器与事件模型
bot.py                   Drrr client lifecycle and outbound actions / 客户端生命周期与出站操作
core/                    Configuration, parser, rate limits / 配置、解析、限速
models/                  Drrr message, user, room models / 消息、用户、房间模型
net/session.py           Authenticated HTTP session / 登录态 HTTP 会话
sio/client.py            Engine.IO / Socket.IO client / Socket.IO 客户端
tests/                   Adapter API tests / 适配器 API 测试
API_COVERAGE.md          HTTP, Socket.IO, and event coverage / 接口覆盖表
config.example.txt       Local configuration template / 本地配置模板
~~~

## Test / 测试

Run the repository's local adapter tests:

运行仓库内的适配器测试：

~~~powershell
./.venv/Scripts/python.exe -m unittest discover -s tests
~~~

~~~bash
.venv/bin/python -m unittest discover -s tests
~~~

These tests check adapter routing and protocol behavior locally; they do not exercise every room operation against a live Drrr room.

这些测试在本地检查适配器路由和协议行为，不会在真实 Drrr 房间逐一调用所有房间操作。
