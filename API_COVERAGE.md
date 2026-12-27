# Drrr API 与事件速查 · API and event reference

[简体中文](README.md) · [English](README.en.md) · [Bot](nonebot/adapters/drrr/bot.py) · [API dispatcher](nonebot/adapters/drrr/api.py) · [Events](nonebot/adapters/drrr/event.py)

这里列出适配器显式提供的 35 个动作。下表左侧是 `bot` 方法，右侧是 `await bot.call_api("名称", 参数=值)` 的名称与关键字参数。除本地查询 `bot.find_user` 外，所有方法都使用 `await`。

The tables list all 35 named actions exposed by this adapter. Use the first column as a method on `bot`, or pass the name in the second column to `await bot.call_api(...)` with keyword arguments. Only the local `bot.find_user` helper is synchronous.

```python
# 两种调用等价，选择一种即可 · Equivalent calls, choose one
await bot.send_direct_message("user-id", "hello")
await bot.call_api("send_dm", to="user-id", message="hello")
```

## 消息 · Chat

普通回复首选 `await bot.send(event, message)`。可传字符串、`Message` 或 `MessageSegment`。私信默认回复发送人，缺少收件人 ID、房间不符或账号不符会拒绝发送。`private=True` 可将公聊回复改为私信。

Use `await bot.send(event, message)` for contextual replies. It accepts a string, `Message` or `MessageSegment`. DM replies require a recipient ID. Events from a different room or account are rejected. Use `private=True` to reply privately to a public message.

| `bot` method | `call_api` | 关键字参数 · Keywords | 行为 · Behavior |
| --- | --- | --- | --- |
| `send_message(message, *, plain=True)` | `send_message` | `message, plain=True` | 公聊。`plain=False` 兼容旧版单行转动作行为 · Public chat, optional legacy action formatting |
| `send_direct_message(user_id, message)` | `send_dm` | `to, message` | 私信 · DM |
| `send_url(message, url)` | `send_url` | `message, url` | 公聊附链接 · Public link |
| `send_direct_url(user_id, message, url)` | `send_dm_url` | `to, message, url` | 私信附链接 · Private link |
| `mention(user_id, message)` | `mention` | `to, message` | 按房间成员 ID 提及 · Mention a current member |
| `whisper(message)` | `whisper` | `message` | 小字，`loudness=3`，全房可见 · Quiet public text |
| `me(message)` | `me` | `message` | 公开动作 · Public `/me` action |

`MessageSegment.text(text)`、`MessageSegment.mention(user_id)`（别名 `at`）和 `MessageSegment.url(url)` 可组合。每条消息最多一个 URL 附件。普通文本每段 140 字符，动作正文每段 136 字符。仅公聊开头的已知成员提及使用平台的 `mention` 字段。

Combine text, mentions and at most one URL attachment. The limit is 140 characters per part or 136 for actions. A leading mention of a known member in public chat sets the platform mention field. Each DM part keeps its recipient and only the final part carries the URL.

## 成员和房间 · Members and rooms

| `bot` method | `call_api` | 关键字参数 · Keywords | 行为 · Behavior |
| --- | --- | --- | --- |
| `find_user(*, name=None, tc=None)` | `find_user` | `name, tc` | 按昵称或 Tripcode 查首个匹配 ID · First matching ID or `None` |
| `title(name)` | `title` | `name` | 房名 · Rename room |
| `description(description)` | `description` | `description` | 简介，可清空 · Set or clear description |
| `room_theme(theme)` | `room_theme` | `theme` | `dark` / `light` / `description` |
| `room_limit(limit)` | `room_limit` | `limit` | 正整数，实际范围由服务端决定 · Positive integer, subject to server limits |
| `toggle_knock_limit(enabled)` | `toggle_knock_limit` | `enabled` | 敲门限制 · Knock limit |
| `chown(user_id)` | `chown` | `receiver` | 转让房主 · Transfer ownership |
| `kick(user_id)` | `kick` | `receiver` | 踢出 · Kick |
| `ban(user_id)` | `ban` | `receiver` | 封禁 · Ban |
| `unban(user_id)` | `unban` | `receiver` | 解封 · Unban |
| `set_game_state(user_id, key, enabled)` | `set_game_state` | `receiver, key, enabled` | 游戏房成员标记，支持 `all` · Member flags including `all` |
| `set_game_default(key, enabled)` | `set_game_default` | `key, enabled` | 游戏房默认标记 · Default member flags |
| `hide_earlier_messages(*, confirmed=False)` | `hide_earlier_messages` | `confirmed=True` | 隐藏早期消息，需房主及明确确认 · Host and confirmation required |
| `leave_room()` | `leave_room` | — | 离房并停止该连接 · Leave and stop this connection |

`enabled` 须为布尔值。游戏房 `key` 仅支持 `player` 和 `alive`。敲门限制、游戏标记和历史分界在本地检查房主身份。其余操作仍受服务端权限限制。插件须自行判断发起命令的用户是否有权执行管理操作。

Pass booleans for `enabled`. Game-room flags are `player` and `alive`. Knock limits, game flags and history markers check local host status. The server enforces room permissions. Plugins are responsible for authorizing the user who issued a command.

## 音乐 · Music

| `bot` method | `call_api` | 关键字参数 · Keywords | 行为 · Behavior |
| --- | --- | --- | --- |
| `music(name, url, *, add_to_playlist=None)` | `music` | `name, url, add_to_playlist` | 提交分享表单 · Submit a media URL |
| `music_skip()` | `music_skip` | — | 发送 `/skip` · Request a skip |
| `toggle_dj_mode(enabled=True)` | `toggle_dj_mode` | `enabled` | DJ 模式 · DJ mode |
| `toggle_music_full_mode(enabled=True)` | `toggle_music_full_mode` | `enabled` | 完整时长模式 · Full-length mode |
| `share_apple_music(item_id, media_type, store, *, add_to_playlist=None)` | `share_apple_music` | `item_id, type, store, add_to_playlist` | 返回 HTTP 结果 · HTTP response |
| `start_netease_login()` | `start_netease_login` | — | 发送 `netease-login` · Emits a login event |
| `netease_song_url(song_id, level="standard", *, timeout=10)` | `netease_song_url` | `song_id, level, timeout` | 等待成功或失败事件 · Waits for a response or failure |

这些接口仅传递平台请求。HTTP 接受表单不代表音乐已开始播放。观察 `music`、`playlist` 和 `playlist-add` 通知确认后续状态。

These calls forward requests to Drrr. A successful submission does not guarantee playback. Observe `music`, `playlist` and `playlist-add` notices for subsequent state changes.

## HTTP 和 Socket.IO · Transport access

| `bot` method | `call_api` | 关键字参数 · Keywords | 行为 · Behavior |
| --- | --- | --- | --- |
| `get(path, **kwargs)` | `get` | `path, params, headers, timeout` | 同源 GET · Same-origin GET |
| `post(path, **kwargs)` | `post` | `path, params, data, json_body, headers, timeout` | 同源 POST · Same-origin POST |
| `post_legacy(data, *, loudness=None)` | `post_legacy` | `data, loudness` | 原始房间表单 · Raw room form |
| `get_lounge_legacy(*, timeout=5)` | `get_lounge_legacy` | `timeout` | 大厅 JSON · Lounge JSON |
| `get_talks_legacy(url, *, timeout=4)` | `get_talks_legacy` | `url, timeout` | 指定站内消息地址 · Drrr talks URL |
| `emit_socket(event, data=None)` | `socket_emit` | `event, data` | 只发不等 · Emit only |
| `request_socket(event, data, response_events, *, timeout=10, response_match=None)` | `socket_request` | `event, data, response_events, timeout, response_match` | 等待匹配事件 · Await a matching event |

`get` / `post` 只接受 `https://drrr.com` 或相对路径，禁用重定向。底层接口直接提交调用者提供的内容，勿把用户输入直接作为请求路径、表单或事件名。`response_match` 匹配响应对象的顶层字段。一个响应只交给首个符合条件的等待者。

HTTP helpers accept relative paths or `https://drrr.com` only and do not follow redirects. Low-level calls submit the supplied payload directly. Keep user input out of raw paths, forms and event names. `response_match` checks top-level fields for equality. Each response resolves only the first matching waiter.

## 返回和错误 · Results and errors

| 调用 · Call | 返回 · Result |
| --- | --- |
| 房间表单 · Room forms | `{"api": "...", "ok": true, "parts": 1}`，`parts` 为接受的表单数 · Number of accepted parts |
| HTTP、兼容读取、Apple Music · HTTP, legacy reads and Apple Music | `{"status_code": 200, "ok": true, "url": "...", "data": ...}`，调用者检查状态 · Check the status and body |
| `socket_emit`, `start_netease_login` | `{"api": "...", "sent": true}`，仅表示已发出 · Sent only |
| `socket_request`, `netease_song_url` | `{"event": "...", "data": ...}`，检查成功或失败事件 · Inspect the event name |
| `find_user` | `str` / `None` |

- `nonebot.exception.ActionFailed` 表示房间表单被拒，未发出的后续分段会停止。A rejected form stops the remaining parts.
- `nonebot.exception.NetworkError` 表示掉线、网络错误或等待超时。An offline bot, a network error or a timed-out response. A failed request may already have reached the server.
- `nonebot.exception.ApiNotAvailable` 表示动作名未知。The requested action is unknown.
- `ValueError`、`TypeError` 和 `PermissionError` 表示本地参数或权限检查失败。Local argument or permission checks failed.

## 事件分类 · Event categories

| NoneBot matcher | 事件类 · Class | `event.get_event_name()` |
| --- | --- | --- |
| `on_message` / `on_command` | `RoomMessageEvent` | `message`, `me`, `url` |
| `on_message` / `on_command` | `PrivateMessageEvent` | `dm`, `dm_url` |
| `on_notice` | `NoticeEvent` | `join`, `leave`, `new-host`, `kick`, `ban`, `unban`, `room-profile`, `user-profile`, `new-description`, `music`, `playlist`, `playlist-add`, `knock`, `roll`, `player`, `alive`, `game_default`, `censor` |
| `on_metaevent` | `MetaEvent` | `system`, `async-response`, `error`，未知类型保留原名 · Unknown types retain their name |
| `on_metaevent` | `DrrrSocketEvent` | 原始事件名，如 `new-talk`、`rewind` · Original Socket.IO name |

`event.raw_message` 保存类型化的 talk，`event.raw` 保存原始数据。原始 Socket.IO 事件可能含补发、机器人自己的发言及私信。设置 `raw_events=false` 可关闭该额外事件流，不影响正常事件和请求响应。

`event.raw_message` holds the parsed talk and `event.raw` holds the original data. Socket.IO events can include replays, self messages and DMs. Set `raw_events=false` to disable this extra stream without disabling normal events or request matching.

## 覆盖边界 · Scope

连接、进房、心跳和断线恢复由驱动生命周期管理。浏览器界面、Service Worker 推送订阅的创建、未来新增的私有接口不在覆盖范围内。测试使用模拟传输，不会向线上房间提交管理操作。

Connection setup, joining, heartbeat and recovery belong to the driver lifecycle. Browser rendering, creating browser push subscriptions and future undocumented endpoints are outside this scope. The [contract tests](tests/test_adapter_api.py) use offline transports and do not perform live moderation.
