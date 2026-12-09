from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from typing import Any
from weakref import WeakKeyDictionary

from nonebot.adapters.onebot.v11 import Bot
from nonebot.adapters.onebot.v11.exception import ActionFailed, NetworkError
from nonebot.log import logger

GET_IMAGE_TIMEOUT = 10
GET_IMAGE_FAILURE_LIMIT = 3
GET_IMAGE_COOLDOWN = 120


class ImageDownloadUnavailable(ValueError):
    """OneBot cannot provide the image at the moment."""


@dataclass
class _DownloadState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    consecutive_failures: int = 0
    retry_at: float = 0


_states: WeakKeyDictionary[Bot, _DownloadState] = WeakKeyDictionary()


async def get_onebot_image(bot: Bot, file: str) -> dict[str, Any]:
    if not file:
        raise ValueError("无法获取图片下载地址，请重发原图。")
    state = _states.get(bot)
    if state is None:
        state = _states[bot] = _DownloadState()

    # Serialize lookups for each connection so a batch cannot outrun the failure limit.
    async with state.lock:
        if monotonic() < state.retry_at:
            raise ImageDownloadUnavailable("QQ 图片下载暂时不可用，请稍后再试。")
        try:
            async with asyncio.timeout(GET_IMAGE_TIMEOUT):
                info = await bot.get_image(file=file)
        except (TimeoutError, ActionFailed, NetworkError) as exc:
            state.consecutive_failures += 1
            if state.consecutive_failures >= GET_IMAGE_FAILURE_LIMIT:
                state.retry_at = monotonic() + GET_IMAGE_COOLDOWN
                logger.warning("OneBot get_image 下载失败，暂停取图请求 {} 秒", GET_IMAGE_COOLDOWN)
            raise ImageDownloadUnavailable("QQ 图片下载暂时不可用，请稍后再试。") from exc

        state.consecutive_failures = 0
        state.retry_at = 0
        return info
