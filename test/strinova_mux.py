from __future__ import annotations

import asyncio
import inspect
import struct
from contextlib import asynccontextmanager, suppress
from dataclasses import replace

import httpx

from kanamibot.strinova.client import Settings, StrinovaClient

HEADER = struct.Struct("<HBBB3xII")
REQUEST = struct.Struct("<IBBH")


@asynccontextmanager
async def mux_client(handler, settings=None, *, required_key=None, web_transport=None):
    """Run the production client against a loopback LocalMux peer for request assertions."""
    settings = settings or Settings()
    sessions = []

    async def serve(reader, writer):
        try:
            while True:
                magic, version, kind, _, stream, length = HEADER.unpack(
                    await reader.readexactly(HEADER.size)
                )
                assert (magic, version) == (0x5342, 1)
                payload = await reader.readexactly(length)
                if kind == 1:
                    assert stream == 0
                    if required_key is not None and payload != required_key.encode("ascii"):
                        writer.write(HEADER.pack(0x5342, 1, 3, 0, 0, 0))
                        await writer.drain()
                        return
                if kind in (1, 9):
                    assert stream == 0
                    target, reply = "/health", 2 if kind == 1 else 10
                else:
                    assert kind == 4 and stream != 0
                    timeout_ms, _, _, target_length = REQUEST.unpack_from(payload)
                    target_bytes = payload[REQUEST.size :]
                    assert len(target_bytes) == target_length
                    assert timeout_ms == int(settings.timeout * 1000)
                    target, reply = target_bytes.decode("utf-8"), 5
                request = httpx.Request("GET", f"http://127.0.0.1{target}")
                response = handler(request)
                if inspect.isawaitable(response):
                    response = await response
                body = response.content
                if reply == 5:
                    body = struct.pack("<HH", response.status_code, 0) + body
                writer.write(HEADER.pack(0x5342, 1, reply, 0, stream, len(body)) + body)
                await writer.drain()
        except (EOFError, OSError, httpx.ConnectError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    def accept(reader, writer):
        sessions.append(asyncio.create_task(serve(reader, writer)))

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        async with StrinovaClient(
            replace(settings, local_mux_port=port), web_transport=web_transport
        ) as client:
            yield client
    finally:
        server.close()
        for session in sessions:
            if not session.done():
                session.cancel()
        for session in sessions:
            with suppress(asyncio.CancelledError):
                await session
        await server.wait_closed()
