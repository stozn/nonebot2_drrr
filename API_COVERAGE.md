# Drrr API coverage

## Scope

This matrix covers the known Drrr bot-facing HTTP and Socket.IO surface
implemented by this adapter. Drrr does not publish a stable, complete server
API specification, so this matrix cannot promise coverage of private or
undocumented server endpoints.

## HTTP and room actions

| Surface | NoneBot API | Status |
| --- | --- | --- |
| Generic authenticated Drrr GET/POST | `get`, `post` | Implemented with same-origin URL validation, the shared cookie session, and global throttling |
| Legacy room POST | `post_legacy` | Implemented; returns the underlying HTTP send result |
| Public message, private message, URL, private URL | `send_message`, `send_dm`, `send_url`, `send_dm_url` | Implemented |
| Quiet text, action text, mention | `whisper`, `me`, `mention` | Implemented |
| Music share and skip | `music`, `music_skip`, `share_apple_music` | Implemented |
| Room host and member moderation | `chown`, `kick`, `ban`, `unban` | Implemented |
| Room title, description, theme, limit | `title`, `description`, `room_theme`, `room_limit` | Implemented |
| Knock limit, DJ mode, full music mode | `toggle_knock_limit`, `toggle_dj_mode`, `toggle_music_full_mode` | Implemented |
| Game player/alive settings | `set_game_state`, `set_game_default` | Implemented |
| Hide earlier messages | `hide_earlier_messages` | Implemented; requires `confirmed=True`, and the existing client still requires bot host status |
| Current user lookup | `find_user` | Implemented against the in-memory room user list |
| Lounge and legacy talks reads | `get_lounge_legacy`, `get_talks_legacy` | Implemented |

Generic `get`/`post` can call other Drrr HTTP paths on `https://drrr.com` without
passing the logged-in cookie to another host. Room login and PoW-based joining
remain adapter lifecycle operations; reconnect and room-state refresh are also
owned by `BotClient`.

## Frontend helper mapping

The reviewed Drrr frontend helper methods are accounted for as follows. The
frontend bundle itself is not included in this adapter-only repository.

| Frontend helper | Adapter equivalent | Notes |
| --- | --- | --- |
| `get`, `post`, `post_legacy` | `get`, `post`, `post_legacy` | Same authenticated session and throttling |
| `get_lounge_legacy`, `get_talks_legacy` | Same-named APIs | HTTP response body is returned in the response envelope |
| `share_apple_music`, `music_skip` | Same-named APIs | Uses the Drrr room HTTP endpoint |
| `start_netease_login`, `netease_song_url` | Same-named APIs | Uses Socket.IO and matches the song response by ID |
| `post_room_join` | Adapter startup / `HttpSession.join_room` | Includes the existing challenge flow |
| `init_conn`, `disconnet_conn` | Adapter/client startup and shutdown | Connection ownership stays with `BotClient` |
| `wait_until_event` | `socket_request` | Registers the response waiter before emitting |
| `bumpActive` | `BotClient` keepalive loop | Internal activity tracking |
| `push_notification_subscribe_all_messages` | `socket_emit("config", {"push_all_messages": ...})` | Raw event access is available through `socket_emit` |
| `push_notification_subscribe`, `push_notification_unsubscribe` | `socket_emit("webpush-subscribe", config)` / `socket_emit("webpush-unsubscribe")` | Subscribe requires a caller-provided browser push subscription payload |
| `get_push_config` | No bot-side equivalent | Reads the browser Push API/service-worker subscription, so it cannot be created by this adapter |

The bot starts with web push disabled. The wire events for configuring an
existing web-push subscription remain callable through `socket_emit`, while
creating or unregistering a browser subscription remains the browser's job.

## Socket.IO

| Surface | NoneBot API | Status |
| --- | --- | --- |
| Emit a Drrr event | `socket_emit(event, data)` | Implemented on the active Socket.IO connection |
| Emit and await named response events | `socket_request(event, data, response_events, timeout=...)` | Implemented with optional response matching in `BotClient` |
| NetEase login and song URL exchange | `start_netease_login`, `netease_song_url` | Implemented using Drrr's `netease-login` and `netease-song` events |
| Incoming Socket.IO event | `DrrrSocketEvent` / NoneBot `on_metaevent` | Every event name and payload is preserved |
| Connect/disconnect/recovery | Adapter lifecycle callbacks | Managed by the adapter and existing client |
| Room join and PoW challenge | Adapter startup / `HttpSession.join_room` | Implemented as lifecycle; the adapter does not switch its live room with a standalone `post_room_join` call |

## Incoming room talks

Every known `MessageType` is assigned a NoneBot category and retains its exact
event name and source `Message`. Chat messages and DMs use `message`, room
notices use `notice`, and system/async/internal types use `meta_event`. Unknown
future message types are preserved as `UnknownMessage` with the complete source
payload instead of being dropped by the parser.

## Browser-only frontend behavior

The browser's service-worker push subscription getter and page UI rendering
helpers remain browser-only. The bot starts with push disabled and owns its
Socket.IO connection itself. `init_conn`, disconnect/recovery, challenge
solving, and room joining are lifecycle responsibilities rather than callable
NoneBot room actions.

## Verification

[`tests/test_adapter_api.py`](tests/test_adapter_api.py) checks every explicit room action, generic
HTTP routing and same-origin restriction, Socket.IO emit/response routing, and
the mapping/preservation of all known and unknown incoming message types.
These tests verify routing locally. They do not send every operation to a live
Drrr room; a live test for irreversible or host-only operations must be run
individually in a controlled room.
