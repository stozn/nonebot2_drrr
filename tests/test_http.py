"""Real URL encoding over loopback plus status and retry behavior."""

import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from test_adapter_api import response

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
        self.http = HttpSession(username="OfflineTest")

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
        def not_json():
            raise ValueError()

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
            self.http._post = AsyncMock(
                return_value=SimpleNamespace(status_code=200, json=not_json, text=text)
            )
            self.assertEqual(await self.http.send_post({"message": "hello"}), expected)
