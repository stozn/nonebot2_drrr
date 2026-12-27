"""HTTP 会话层。

基于 NoneBot Driver 的账号会话，负责以下操作

- 登录：GET 首页提取 token/nonce/timestamp/difficulty，求解 PoW 后 POST 提交
- 恢复登录：从 cookie 文件加载登录态
- 进入房间：GET 房间页提取 PoW 挑战，带 ``challenged`` 提交
- 发送消息：POST ``/room/?ajax=1&api=json``
- 全局 QPS 限速：保证任意两次请求之间至少间隔 ``qps`` 秒
- Cookie 持久化：保存到 ``cookies/<name>.cookie``，支持断线恢复

所有公开方法均为 async，且自带 QPS 限速。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from email.message import Message as Headers
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request as CookieRequest

from nonebot.drivers import Cookies, Request, Response
from nonebot.exception import NetworkError

from nonebot.adapters import Adapter as BaseAdapter

from .log import log

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

ENDPOINT = "https://drrr.com"
COOKIE_DIR = "cookies"
MAX_RETRIES = 10


def retry_after(value: str | None, attempt: int) -> float:
    """解析 Retry-After 的秒数或 HTTP 日期，缺省时逐步延长冷却时间。"""
    if value:
        value = value.strip()
        try:
            if value.isdecimal():
                return max(1.0, float(value))
            return max(1.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return min(15 * 2**attempt, 60)


@dataclass(slots=True)
class LoginResult:
    """登录/进房结果。"""

    ok: bool
    location: str = ""
    body: str = ""
    status: int = 0


def solve_challenge(nonce: str, timestamp: str, difficulty: int) -> dict[str, Any]:
    """求解 drrr.com 的 PoW（Proof of Work）挑战。

    与前端 JS 一致：``sha256(nonce + timestamp + counter)`` 的十六进制结果
    以 ``difficulty`` 个 ``0`` 开头，``counter`` 从 1 开始递增。

    Args:
        nonce: 页面下发的随机数。
        timestamp: 页面下发的时间戳。
        difficulty: 难度（前导 0 个数）。

    Returns:
        与前端格式一致的 solved 字典（challenged 参数值）。
    """
    prefix = "0" * int(difficulty)
    counter = 1
    while True:
        h = hashlib.sha256(f"{nonce}{timestamp}{counter}".encode()).hexdigest()
        if h.startswith(prefix):
            break
        counter += 1
    return {
        "hash": h,
        "nonce": nonce,
        "timestamp": str(timestamp),
        "counter": counter,
        "difficulty": str(difficulty),
    }


class RoomUnavailable(Exception):
    """服务器明确拒绝进入该房间，自动重试应停止。"""


def response_text(response: Response) -> str:
    content = response.content
    if isinstance(content, bytes):
        return content.decode("utf-8", errors="replace")
    return content or ""


class _CookieResponse:
    """Present all Set-Cookie headers to the standard library cookie policy."""

    def __init__(self, response: Response):
        self.headers = Headers()
        for value in response.headers.getall("Set-Cookie", []):
            self.headers.add_header("Set-Cookie", value)

    def info(self) -> Headers:
        return self.headers


class HttpSession:
    """Per-account state. NoneBot owns the network clients."""

    def __init__(
        self,
        adapter: BaseAdapter,
        *,
        username: str,
        qps: float = 0.0,
        ua: str = DEFAULT_UA,
        cookie_dir: str = COOKIE_DIR,
    ) -> None:
        self.adapter = adapter
        self.username = username
        self.qps_interval = max(qps, 0.0)
        self.ua = ua

        # cookie 持久化
        self.cookie_dir = cookie_dir
        if not username or any(ch in username for ch in "/\\:\x00"):
            raise ValueError("Invalid Drrr account name")
        self.cookie_file = os.path.join(self.cookie_dir, f"{username}.cookie")

        self.cookies = Cookies()
        self._qps_last = 0.0
        self._qps_lock = asyncio.Lock()
        self._cooldown_until = 0.0

    # ------------------------------------------------------------------
    # 会话管理
    # ------------------------------------------------------------------
    async def close(self) -> None:
        self.cookies.clear()

    # ------------------------------------------------------------------
    # QPS 限速
    # ------------------------------------------------------------------
    async def _throttle(self) -> None:
        """全局 QPS 限速：保证任意两次请求之间至少间隔 qps 秒。"""
        async with self._qps_lock:
            now = time.monotonic()
            wait = max(self._qps_last + self.qps_interval, self._cooldown_until) - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._qps_last = time.monotonic()

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------
    def prepare(self, method: str, url: str, **options: Any) -> Request:
        """Build a new request on each attempt, including WebSocket reconnects."""
        request = Request(method, url, **options)
        request.headers.setdefault("User-Agent", self.ua)
        # Some drivers only forward headers during WebSocket upgrades. Let
        # CookieJar select valid cookies for this URL, including the path.
        request.headers.update(self.cookies.as_header(request))
        return request

    async def _send(self, method: str, url: str, **options: Any) -> Response:
        await self._throttle()
        options.setdefault("timeout", 30)
        # Login and room operations inspect the original Location and status.
        request = self.prepare(method, url, auto_redirects=False, **options)
        try:
            response = await self.adapter.request(request)
        except NetworkError:
            raise
        except Exception as exc:
            # Driver libraries use different exceptions. Never retry an
            # ambiguous write or copy full request URLs into the error.
            raise NetworkError("Drrr", f"HTTP {method} failed ({type(exc).__name__})") from exc
        if response.request is None:
            response.request = request
        if "Set-Cookie" in response.headers:
            # CookieJar uses response.info() only. Typeshed expects a concrete HTTPResponse.
            self.cookies.jar.extract_cookies(
                _CookieResponse(response),  # type: ignore[arg-type]
                CookieRequest(str(request.url)),
            )
        return response

    async def _get(self, url: str, **kwargs: Any) -> Response:
        return await self._send("GET", url, **kwargs)

    async def _post(self, url: str, **kwargs: Any) -> Response:
        return await self._send("POST", url, **kwargs)

    @staticmethod
    def _drrr_url(path: str) -> str:
        """Resolve a Drrr endpoint without allowing the session cookie off-site."""
        if not isinstance(path, str) or not path:
            path = "/"
        url = urljoin(f"{ENDPOINT}/", path)
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "drrr.com":
            raise ValueError("Drrr requests must target https://drrr.com")
        if parsed.netloc.lower() != "drrr.com" or "\\" in path:
            raise ValueError("Drrr request URL must not override host credentials or port")
        return url

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - forwarded to the driver's Request
    ) -> Response:
        """Make an authenticated Drrr GET/POST request with global throttling.

        This is the low-level counterpart of the web client's ``DRRRAPI.get``
        and ``DRRRAPI.post`` helpers. Relative paths and absolute Drrr URLs are
        accepted; off-site URLs are rejected to protect the room cookie.
        """
        verb = method.upper()
        if verb not in {"GET", "POST"}:
            raise ValueError("Drrr adapter supports GET and POST requests")
        url = self._drrr_url(path)
        kwargs: dict[str, Any] = {}
        if headers and any(
            k.strip().lower() in {"host", "cookie", "authorization"} for k in headers
        ):
            raise ValueError("Session headers cannot be overridden")
        if params is not None:
            kwargs["params"] = params
        if data is not None:
            kwargs["data"] = data
        if json_body is not None:
            kwargs["json"] = json_body
        if headers is not None:
            kwargs["headers"] = headers
        if timeout is not None:
            kwargs["timeout"] = timeout
        if verb == "GET":
            return await self._get(url, **kwargs)
        return await self._post(url, **kwargs)

    # ------------------------------------------------------------------
    # HTML 表单字段提取
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_field(html: str, name: str) -> str | None:
        """从 HTML 表单中提取隐藏字段值（兼容 data-value 与 value）。"""
        m = re.search(name + r'"(?: data-value| value)="([^"]*)"', html)
        if m:
            return m.group(1)
        m = re.search(r'name="' + name + r'"[^>]*(?: data-value| value)="([^"]*)"', html)
        return m.group(1) if m else None

    # ------------------------------------------------------------------
    # 登录
    # ------------------------------------------------------------------
    async def get_login_page(self) -> dict[str, str] | None:
        """GET 首页，提取登录表单的 token 与 PoW 挑战字段。"""
        try:
            resp = await self._get(f"{ENDPOINT}/")
        except NetworkError as e:
            log("ERROR", "获取登录页失败: %s", e)
            return None
        if resp.status_code != 200:
            log("ERROR", "获取登录页失败，status=%s", resp.status_code)
            return None
        html = response_text(resp)
        fields: dict[str, str] = {}
        for key in ("token", "nonce", "timestamp", "difficulty"):
            value = self._extract_field(html, key)
            if not value:
                return None
            fields[key] = value
        return fields

    async def post_login(self, page: dict[str, str], tc: str = "") -> LoginResult:
        """求解 PoW 并提交登录表单。"""
        solved = await asyncio.to_thread(
            solve_challenge, page["nonce"], page["timestamp"], int(page["difficulty"] or 1)
        )
        data = {
            "name": self.username,
            "tripcode": tc,
            "login": "ENTER",
            "token": page["token"],
            "nonce": page["nonce"],
            "timestamp": str(page["timestamp"]),
            "difficulty": str(page["difficulty"]),
            "challenged": json.dumps(solved),
        }
        resp = await self._post(f"{ENDPOINT}/", data=data)
        return LoginResult(
            ok=resp.status_code in (200, 302, 303),
            status=resp.status_code,
            location=resp.headers.get("Location", ""),
            body=response_text(resp)[:300],
        )

    async def login(self, tc: str = "") -> bool:
        """执行登录。

        - 优先从 cookie 文件恢复
        - 否则新建登录并保存 cookie

        Returns:
            是否登录成功（进入大厅）。
        """
        if await asyncio.to_thread(os.path.isfile, self.cookie_file):
            if await self.resume():
                return True
            self.cookies.clear()

        log("INFO", "新建登录中")
        for _ in range(MAX_RETRIES):
            page = await self.get_login_page()
            if not page or not page.get("token"):
                log("ERROR", "获取登录 token 失败")
                return False
            result = await self.post_login(page, tc)
            log("DEBUG", "登录响应 HTTP %s", result.status)
            if result.ok and result.location.startswith("/"):
                self.save_cookies()
                log("INFO", "登录成功")
                return True
            log("ERROR", "登录失败: HTTP %s", result.status)
            await asyncio.sleep(2)
        return False

    async def resume(self) -> bool:
        """使用保存的 cookie 恢复登录。"""
        if not self.load_cookies():
            return False
        resp = await self._get(f"{ENDPOINT}/lounge?api=json")
        if resp.status_code in (401, 302, 303):
            return False
        if resp.status_code != 200:
            raise NetworkError("Drrr", f"Session lookup failed (HTTP {resp.status_code})")
        try:
            data = json.loads(resp.content or "")
        except ValueError:
            raise NetworkError("Drrr", "Invalid lounge response") from None
        return isinstance(data, dict) and bool(data.get("profile") or "rooms" in data)

    # ------------------------------------------------------------------
    # Cookie 持久化
    # ------------------------------------------------------------------
    def save_cookies(self) -> None:
        """把当前会话 cookie 保存到文件（JSON 序列化）。"""
        try:
            data = {
                "cookies": [(c.name, c.value) for c in self.cookies.jar if not c.is_expired()],
                "saved_at": int(time.time()),
            }
            os.makedirs(self.cookie_dir, mode=0o700, exist_ok=True)
            with open(
                self.cookie_file,
                "w",
                encoding="utf-8",
                opener=lambda path, flags: os.open(path, flags, 0o600),
            ) as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except Exception as e:
            log("ERROR", "保存 cookie 失败: %s", e)

    def load_cookies(self) -> bool:
        """从文件加载 cookie 到会话。"""
        try:
            with open(self.cookie_file, encoding="utf-8") as fh:
                data = json.load(fh)
            for name, value in data.get("cookies", []):
                self.cookies.set(name, value, domain="drrr.com")
            return True
        except FileNotFoundError:
            return False
        except Exception as e:
            log("WARNING", "加载 cookie 失败: %s", e)
            return False

    # ------------------------------------------------------------------
    # 房间操作
    # ------------------------------------------------------------------
    async def update_room_state(self, room) -> bool:
        """获取房间当前状态并更新 Room 对象。

        Args:
            room: 待更新的 Room 对象。

        Returns:
            是否成功。
        """
        resp = await self._get(f"{ENDPOINT}/json.php?fast=1")
        if resp.status_code != 200:
            raise NetworkError("Drrr", f"Room snapshot failed (HTTP {resp.status_code})")
        try:
            data = json.loads(resp.content or "")
        except ValueError:
            raise NetworkError("Drrr", "Invalid room snapshot") from None
        if not isinstance(data, dict):
            if data == []:
                return False
            raise NetworkError("Drrr", "Invalid room snapshot")
        if not data.get("roomId"):
            return False
        if room.room_id and str(data["roomId"]) != room.room_id:
            raise RoomUnavailable("Account is in a different room")
        return room.update_from_json(data)

    async def join_room(self, room_id: str, room) -> bool:
        """进入房间（带 PoW challenge）。

        Args:
            room_id: 目标房间 ID。
            room: 用于承载房间状态的 Room 对象。

        Returns:
            是否成功进入房间。
        """
        for _ in range(MAX_RETRIES):
            try:
                # 1. 获取房间页，提取 challenge
                resp = await self._get(f"{ENDPOINT}/room/?id={room_id}")
                html = response_text(resp)
                nonce = self._extract_field(html, "nonce")
                timestamp = self._extract_field(html, "timestamp")
                difficulty = self._extract_field(html, "difficulty")
                if nonce and timestamp and difficulty:
                    solved = await asyncio.to_thread(
                        solve_challenge, nonce, timestamp, int(difficulty)
                    )
                    challenged = json.dumps(solved)
                    # 2. 带 challenged 提交进房间
                    resp = await self._get(
                        f"{ENDPOINT}/room/?id={room_id}&challenged={challenged}",
                    )
                    location = resp.headers.get("Location", "")
                    if resp.status_code in (200, 302) and location == "/room/":
                        # 加入已成功。状态接口偶发 520 时只重试读取，避免重复提交进房。
                        for delay in (0, 1, 2, 4):
                            if delay:
                                await asyncio.sleep(delay)
                            try:
                                updated = await self.update_room_state(room)
                            except NetworkError as exc:
                                log("WARNING", "进房后读取状态失败: %s", type(exc).__name__)
                                continue
                            if updated and room.room_id == room_id:
                                log("INFO", "成功加入房间【%s】", room.name)
                                return True
                        log("WARNING", "进入房间成功但无法确认房间信息")
                        return False
                    else:
                        log("WARNING", "进房请求未成功，HTTP %s", resp.status_code)
                else:
                    if resp.status_code in (404, 410) or re.search(
                        r"<p>\s*Room not found\.?\s*</p>", html
                    ):
                        raise RoomUnavailable("房间不存在")
                    if resp.status_code == 403 and re.search(
                        r"<p>\s*You are banned\.?\s*</p>", html
                    ):
                        raise RoomUnavailable("服务器拒绝进房")
                    # Cloudflare 等中间层可能瞬时拦截房间页（返回验证页），
                    # 提取不到挑战表单时不应放弃，稍后重试
                    log("WARNING", "房间页未返回挑战表单（可能被 Cloudflare 拦截），重试中...")
            except NetworkError as e:
                log("ERROR", "进入房间时发生错误: %s", e)
            await asyncio.sleep(1)
        return False

    async def send_post(self, data: dict[str, Any], loudness: int | None = None) -> bool:
        """发送一条房间操作请求（聊天/私信/点歌/管理操作等）。

        Args:
            data: POST 表单字段。
            loudness: 可选，3 表示「轻言细语」（悄悄话保活）。

        Returns:
            是否成功（HTTP 200）。
        """
        payload = dict(data)
        if loudness is not None:
            payload["loudness"] = loudness
        # 避免重放切歌、转让、离房等操作。重发历史分界线还会改变分界时间。
        chat = (
            "message" in payload
            and payload["message"] != "/skip"
            and payload.keys() <= {"message", "url", "to", "mention", "loudness"}
        )
        attempts = min(MAX_RETRIES, 3) if chat else 1
        for attempt in range(attempts):
            try:
                resp = await self._post(f"{ENDPOINT}/room/?ajax=1&api=json", data=payload)
                if resp.status_code == 429:
                    delay = retry_after(resp.headers.get("Retry-After"), attempt)
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)
                    log("WARNING", "服务端限流，暂停请求 %.1f 秒", delay)
                    # 只重试明确被拒的聊天消息。管理操作不可在长时间后自动重放。
                    if attempt + 1 < attempts and delay <= 60:
                        continue
                    return False
                if resp.status_code != 200:
                    return False
                try:
                    result = json.loads(resp.content or "")
                except ValueError:
                    # Older endpoints acknowledge with an empty response or a plain OK.
                    return response_text(resp).strip().lower() in {"", "ok", "success"}
                if isinstance(result, dict):
                    return not (
                        result.get("error")
                        or result.get("type") == "error"
                        or result.get("success") is False
                        or result.get("ok") is False
                        or result.get("redirect")
                    )
                return result is not False and result in (None, True, "", "ok", "success")
            except NetworkError as exc:
                # The server may have applied the action before the connection failed.
                raise NetworkError("Drrr", "Room POST failed") from exc
        return False
