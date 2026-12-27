"""Map NoneBot calls to Drrr room forms and transport operations."""

from __future__ import annotations

import json
from typing import Any

from nonebot.drivers import Response
from nonebot.exception import ApiNotAvailable

from .client import BotClient
from .http import response_text

CHAR_LIMIT = 140
_CHAT = {"send_message", "send_dm", "send_url", "send_dm_url", "whisper", "mention", "me"}
_FIELDS = {
    "chown": ("receiver", "new_host"),
    "kick": ("receiver", "kick"),
    "ban": ("receiver", "ban"),
    "unban": ("receiver", "unban"),
    "title": ("name", "room_name"),
    "description": ("description", "room_description"),
}
_SWITCHES = {
    "toggle_knock_limit": "knock_limit",
    "toggle_dj_mode": "dj_mode",
    "toggle_music_full_mode": "music_full_mode",
}


def _string(data: dict, key: str, *, empty: bool = False) -> str:
    value = data.get(key)
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f"{key} must be a {'string' if empty else 'non-empty string'}")
    return value


def _flag(data: dict, key: str, default: bool | None = None) -> bool:
    value = data.get(key, default)
    if type(value) is not bool:
        raise TypeError(f"{key} must be boolean")
    return value


def _require_host(client: BotClient) -> None:
    if not client.own_user or not client.room.is_host(client.own_user.id):
        raise PermissionError("This action requires the room host")


def _chat(client: BotClient, api: str, data: dict) -> list[dict]:
    text = data.get("message", "")
    if not isinstance(text, str):
        raise TypeError("message must be a string")
    private = api in {"send_dm", "send_dm_url"}
    if not private and (("to" in data and api != "mention") or data.get("private")):
        raise ValueError("Use send_dm or send_dm_url for a private recipient")
    to = _string(data, "to") if private else None
    url = _string(data, "url") if api in {"send_url", "send_dm_url"} else None
    mention = _string(data, "to") if api == "mention" else data.get("mention")
    if mention is not None:
        user = client.room.users.get(str(mention))
        if private or not user or not user.name:
            raise ValueError("Mention requires a current room member and a public message")
        prefix = f"@{user.name}"
        if api == "mention" or not (text == prefix or text.startswith(prefix + " ")):
            text = f"{prefix} {text}".rstrip()
    action = api == "me"
    if api == "send_message" and not _flag(data, "plain", True):
        action = (
            not mention
            and not text.startswith("/")
            and not any(part in text for part in ("\n", "\r", "https://", "http://"))
        )
    if action:
        text = text.lstrip()
    if not text and not url:
        raise ValueError("Empty chat message")
    prefix = "/me " if action else ""
    size = CHAR_LIMIT - len(prefix)
    forms = []
    for i in range(0, len(text) or 1, size):
        form: dict[str, Any] = {"message": prefix + text[i : i + size]}
        if to:
            form["to"] = to
        if api == "whisper":
            form["loudness"] = 3
        forms.append(form)
    if mention:
        forms[0]["mention"] = str(mention)
    if url:
        forms[-1]["url"] = url
    return forms


def _action(client: BotClient, api: str, data: dict) -> dict:
    if api in _FIELDS:
        key, field = _FIELDS[api]
        return {field: _string(data, key, empty=api == "description")}
    if api in _SWITCHES:
        if api == "toggle_knock_limit":
            _require_host(client)
        return {_SWITCHES[api]: str(_flag(data, "enabled", True)).lower()}
    if api == "room_limit":
        limit = data.get("limit")
        if type(limit) is not int or limit <= 0:
            raise ValueError("limit must be a positive integer")
        return {"room_limit": str(limit)}
    if api == "room_theme":
        theme = _string(data, "theme")
        if theme not in {"dark", "light", "description"}:
            raise ValueError("Unsupported theme")
        return {"theme": theme}
    if api in {"set_game_state", "set_game_default"}:
        _require_host(client)
        key = _string(data, "key")
        if key not in {"player", "alive"} or not client.room.game_room:
            raise ValueError("Game rooms accept player and alive flags")
        value = str(_flag(data, "enabled")).lower()
        if api == "set_game_default":
            return {"default[key]": key, "default[value]": value}
        to = _string(data, "receiver")
        if to != "all" and to not in client.room.users:
            raise ValueError("User not in room")
        return {"to": to, key: value}
    if api == "hide_earlier_messages":
        if not _flag(data, "confirmed", False):
            raise PermissionError("Hiding earlier messages requires confirmed=True")
        _require_host(client)
        return {"history_marker": 1}
    if api == "leave_room":
        return {"leave": "leave"}
    if api == "music_skip":
        return {"message": "/skip"}
    if api == "music":
        form = {"music": "music", "name": _string(data, "name"), "url": _string(data, "url")}
        if data.get("add_to_playlist") is not None:
            form["add-to-playlist"] = _string(data, "add_to_playlist")
        return form
    if api == "post_legacy":
        payload = data.get("data")
        if not isinstance(payload, dict) or not payload:
            raise TypeError("Expected a non-empty form dictionary")
        form = payload.copy()
        if data.get("loudness") is not None:
            form["loudness"] = data["loudness"]
        return form
    raise ApiNotAvailable("Drrr", api)


def _response(response: Response) -> dict:
    try:
        body = json.loads(response.content or "")
    except (TypeError, ValueError):
        body = response_text(response)
    return {
        "status_code": response.status_code,
        "ok": 200 <= response.status_code < 300,
        "url": str(response.request.url) if response.request else "",
        "data": body,
    }


async def call(client: BotClient, api: str, data: dict[str, Any]) -> Any:
    if api == "find_user":
        return client.find_user(name=data.get("name"), tc=data.get("tc"))
    if api in {"get", "post"}:
        options = dict(data)
        path = options.pop("path", "/")
        return _response(await client.http.request(api.upper(), path, **options))
    if api in {"get_lounge_legacy", "get_talks_legacy"}:
        lounge = api == "get_lounge_legacy"
        path = "/lounge?api=json" if lounge else _string(data, "url")
        timeout = data.get("timeout", 5 if lounge else 4)
        return _response(await client.http.request("GET", path, timeout=timeout))
    if api == "share_apple_music":
        apple = {key: _string(data, key) for key in ("item_id", "type", "store")}
        apple["music"] = "apple"
        if data.get("add_to_playlist") is not None:
            apple["add-to-playlist"] = _string(data, "add_to_playlist")
        return _response(await client.http.request("POST", "/room/", data=apple))
    if api in {"socket_emit", "start_netease_login"}:
        if api == "start_netease_login":
            await client.emit_socket("netease-login", {})
        else:
            await client.emit_socket(_string(data, "event"), data.get("data"))
        return {"api": api, "sent": True}
    if api in {"socket_request", "netease_song_url"}:
        payload: Any
        expected: Any
        predicate = None
        if api == "netease_song_url":
            song_id = _string(data, "song_id")
            event = "netease-song"
            payload = {"id": song_id, "level": data.get("level", "standard")}
            expected = {"netease-song-response", "netease-song-failed"}

            def predicate(name, body):
                if isinstance(body, dict) and "id" in body:
                    return str(body["id"]) == song_id
                return name == "netease-song-failed"
        else:
            event = _string(data, "event")
            payload = data.get("data")
            expected = data.get("response_events")
            if not isinstance(expected, (list, tuple, set, frozenset)):
                raise TypeError("Expected a collection of response event names")
            fields = data.get("response_match")
            if fields is not None:
                if not isinstance(fields, dict):
                    raise TypeError("response_match must be a dictionary")

                def predicate(name, body):
                    return isinstance(body, dict) and all(
                        k in body and body[k] == v for k, v in fields.items()
                    )

        name, body = await client.socket_request(
            event,
            payload,
            set(expected),
            response_timeout=float(data.get("timeout", 10)),
            predicate=predicate,
        )
        return {"event": name, "data": body}
    forms = _chat(client, api, data) if api in _CHAT else [_action(client, api, data)]
    sent = await client.send_forms(forms)
    return {"api": api, "ok": True, "parts": sent}
