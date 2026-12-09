from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from struct import Struct

DEFAULT_PORT = 19081
_HEADER = Struct("<HBBB3xII")
_REQUEST = Struct("<IBBH")
_RESPONSE = Struct("<HH")
_MAGIC = 0x5342
_VERSION = 1  # Frame version used by the v1.0.0 LocalMux server.
_MAX_PAYLOAD = 16 * 1024 * 1024
_AUTH, _AUTH_OK, _AUTH_ERROR = 1, 2, 3
_QUERY, _RESULT, _CHAT_EVENT, _PING, _PONG = 4, 5, 8, 9, 10


class LocalMuxError(ConnectionError):
    pass


class LocalMuxAuthError(LocalMuxError):
    pass


class LocalMux:
    def __init__(self, port: int, api_key: str) -> None:
        self.port = port
        self._key = api_key.encode("ascii")
        self._connection: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
        self._lock = asyncio.Lock()

    def _disconnect(self) -> asyncio.StreamWriter | None:
        if self._connection is None:
            return None
        _, writer = self._connection
        self._connection = None
        writer.close()
        return writer

    async def aclose(self) -> None:
        writer = self._disconnect()
        if writer is not None:
            with suppress(OSError):
                await writer.wait_closed()

    @asynccontextmanager
    async def _operation(self, timeout: float) -> AsyncIterator[None]:
        async with asyncio.timeout(timeout):
            async with self._lock:
                try:
                    yield
                except (OSError, EOFError, asyncio.CancelledError):
                    # Closing releases server-side streams and discards any late reply.
                    self._disconnect()
                    raise

    async def health(self, timeout: float) -> bytes:
        async with self._operation(timeout):
            if self._connection is None:
                self._connection = await asyncio.open_connection("127.0.0.1", self.port)
                return await self._exchange(_AUTH, _AUTH_OK, 0, self._key)
            return await self._exchange(_PING, _PONG, 0)

    async def query(self, target: str, timeout: float) -> tuple[int, bytes]:
        route = target.encode("utf-8")
        if len(route) > 65535:
            raise ValueError("LocalMux 查询路径过长。")
        payload = _REQUEST.pack(int(timeout * 1000), 0, 0, len(route)) + route
        async with self._operation(timeout):
            # Only one request per connection is in flight, so stream 1 can be reused.
            response = await self._exchange(_QUERY, _RESULT, 1, payload)
            if len(response) < _RESPONSE.size:
                raise LocalMuxError("LocalMux 响应不完整。")
            status, _ = _RESPONSE.unpack_from(response)
            return status, response[_RESPONSE.size :]

    async def _exchange(
        self, kind: int, expected: int, stream: int, payload: bytes = b""
    ) -> bytes:
        if self._connection is None:
            raise LocalMuxError("LocalMux 连接已关闭。")
        reader, writer = self._connection
        writer.write(_HEADER.pack(_MAGIC, _VERSION, kind, 0, stream, len(payload)) + payload)
        await writer.drain()
        while True:
            header = await reader.readexactly(_HEADER.size)
            magic, version, reply, _, reply_stream, length = _HEADER.unpack(header)
            if magic != _MAGIC or version != _VERSION or length > _MAX_PAYLOAD:
                raise LocalMuxError("LocalMux 响应帧无效。")
            body = await reader.readexactly(length)
            if reply == _CHAT_EVENT:
                continue
            if reply == _AUTH_ERROR:
                raise LocalMuxAuthError("LocalMux 鉴权失败。")
            if (reply, reply_stream) != (expected, stream):
                raise LocalMuxError("LocalMux 响应与请求不匹配。")
            return body
