"""Real URL encoding over loopback plus status and retry behavior."""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from nonebot.config import Config, Env
from nonebot.drivers import Request, Response, combine_driver
from nonebot.drivers.aiohttp import Driver as AiohttpDriver
from nonebot.drivers.httpx import Driver as HttpxDriver
from nonebot.drivers.websockets import Mixin as WebSocketsMixin
from nonebot.exception import NetworkError
from test_adapter_api import response

from nonebot.adapters.drrr import Adapter, AdapterConfig
from nonebot.adapters.drrr.http import HttpSession, retry_after


async def receive_form(callback, reader, writer):
    try:
        header = await reader.readuntil(b"\r\n\r\n")
        request, *lines = header.decode("ascii").strip().split("\r\n")
        headers = {}
        for line in lines:
            key, value = line.split(": ", 1)
            headers[key.lower()] = value
        content = await reader.readexactly(int(headers["content-length"]))
        callback(request, headers, parse_qs(content.decode("ascii")))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b'Content-Length: 11\r\nConnection: close\r\n\r\n{"ok":true}'
        )
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


class HttpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.driver = AiohttpDriver(Env(_env_file=None), Config(_env_file=None))
        self.adapter = Adapter(self.driver, settings=AdapterConfig())
        self.http = HttpSession(self.adapter, username="OfflineTest")

    async def asyncTearDown(self):
        await self.http.close()

    async def test_real_post_preserves_private_recipient_text_and_url(self):
        received = []

        async def receive(reader, writer):
            await receive_form(lambda req, _, body: received.append((req, body)), reader, writer)

        form = {
            "message": "你好 &+?#= 🌱",
            "to": "recipient",
            "url": "https://example.org/?q=a+b&v=2",
        }
        async with await asyncio.start_server(receive, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            with (
                patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
                patch("nonebot.adapters.drrr.http.ENDPOINT", f"http://127.0.0.1:{port}"),
            ):
                self.assertTrue(await asyncio.wait_for(self.http.send_post(form), timeout=5))
        self.assertEqual(
            received, [("POST /room/?ajax=1&api=json HTTP/1.1", {k: [v] for k, v in form.items()})]
        )

    async def test_requests_pass_through_driver_with_typed_options(self):
        with patch.object(self.driver, "request", new_callable=AsyncMock) as send:
            send.return_value = Response(200, content=b'{"ok":true}')
            await self.http.request(
                "POST",
                "/room/?original=1",
                params={"lang": "zh"},
                json_body={"example": "中文"},
                headers={"X-Test": "yes"},
                timeout=4,
            )
            send.assert_awaited_once()
            (request,) = send.await_args.args
            self.assertIsInstance(request, Request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(dict(request.url.query), {"original": "1", "lang": "zh"})
            self.assertEqual(request.headers["X-Test"], "yes")
            self.assertEqual(request.json, {"example": "中文"})
            self.assertEqual(request.timeout, 4)
            self.assertIs(request.auto_redirects, False)
            send.side_effect = RuntimeError("driver-specific connection error")
            with self.assertRaises(NetworkError):
                await self.http.send_post({"message": "one"})
            self.assertEqual(send.await_count, 2)
            send.side_effect = asyncio.CancelledError
            with self.assertRaises(asyncio.CancelledError):
                await self.http.request("GET", "/lounge")

    async def test_aiohttp_redirect_and_cookie_handling(self):
        await self._check_redirect(self.http)

    async def test_httpx_redirect_and_cookie_handling(self):
        driver = combine_driver(HttpxDriver, WebSocketsMixin)(
            Env(_env_file=None), Config(_env_file=None)
        )
        session = HttpSession(Adapter(driver, settings=AdapterConfig()), username="Tester")
        await self._check_redirect(session)

    async def _check_redirect(self, session):
        paths = []

        async def redirect(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            path = head.split(b" ")[1]
            paths.append(path)
            writer.write(
                b"HTTP/1.1 302 Found\r\nLocation: /next\r\n"
                b"Set-Cookie: fixture=local; Path=/\r\n"
                b"Set-Cookie: extra=room; Path=/room/\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        with patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
            async with await asyncio.start_server(redirect, "127.0.0.1", 0) as server:
                base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
                result = await session._get(base + "/initial")
        self.assertEqual(paths, [b"/initial"])
        self.assertEqual(result.status_code, 302)
        self.assertEqual(result.headers["Location"], "/next")
        self.assertEqual(len(result.headers.getall("Set-Cookie")), 2)
        room = session.prepare("GET", base + "/room/")
        self.assertEqual(set(room.headers["Cookie"].split("; ")), {"fixture=local", "extra=room"})
        ws = session.prepare("GET", base.replace("http:", "ws:") + "/conn/")
        self.assertEqual(ws.headers["Cookie"], "fixture=local")

    async def test_account_state_is_scoped_rotated_and_expired(self):
        other = HttpSession(self.adapter, username="Other")
        with patch.object(self.driver, "request", new_callable=AsyncMock) as send:
            send.side_effect = [
                Response(200, headers={"Set-Cookie": "fixture=first; Secure; Path=/"}),
                Response(200, headers={"Set-Cookie": "fixture=second; Secure; Path=/"}),
                Response(200, headers={"Set-Cookie": "fixture=; Max-Age=0; Path=/"}),
            ]
            ws_url = "wss://drrr.com/conn/"
            await self.http.request("GET", "/")
            self.assertNotIn("Cookie", other.prepare("GET", ws_url).headers)
            self.assertNotIn("Cookie", self.http.prepare("GET", "https://example.invalid/").headers)
            self.assertNotIn("Cookie", self.http.prepare("GET", "ws://drrr.com/conn/").headers)
            await self.http.request("GET", "/")
            self.assertEqual(send.await_args.args[0].headers["Cookie"], "fixture=first")
            self.assertEqual(self.http.prepare("GET", ws_url).headers["Cookie"], "fixture=second")
            await self.http.request("GET", "/")
            self.assertNotIn("Cookie", self.http.prepare("GET", ws_url).headers)

    async def test_rate_limit_only_retries_rejected_chat(self):
        limited = response({}, 429)
        limited.headers["Retry-After"] = "2"
        for form in [{"leave": "leave"}, {"message": "/skip"}, {"new_host": "target"}]:
            self.http._post = AsyncMock(return_value=limited)
            self.assertFalse(await self.http.send_post(form))
            self.http._post.assert_awaited_once()
        self.http._post = AsyncMock(side_effect=[limited, response({"ok": True})])
        self.assertTrue(await self.http.send_post({"message": "text", "to": "friend"}))
        self.assertEqual(self.http._post.await_count, 2)
        for call in self.http._post.await_args_list:
            self.assertEqual(call.kwargs["data"]["to"], "friend")
        self.assertEqual(retry_after("bad value", 0), 15)
        self.assertEqual(retry_after("80", 0), 80)
        self.assertEqual(retry_after(None, 20), 60)

    async def test_reject_html_and_error_bodies_even_when_status_is_200(self):
        for body in (
            {"type": "error"},
            {"redirect": "/"},
            {"ok": False},
            {"success": False},
            False,
        ):
            self.http._post = AsyncMock(return_value=response(body))
            self.assertFalse(await self.http.send_post({"message": "hello"}))
        for text, expected in [("<html>Login</html>", False), ("OK", True), ("", True)]:
            self.http._post = AsyncMock(return_value=Response(200, content=text))
            self.assertEqual(await self.http.send_post({"message": "hello"}), expected)
