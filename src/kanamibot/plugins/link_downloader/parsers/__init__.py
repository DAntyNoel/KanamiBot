from __future__ import annotations

from ..config import Settings
from ..models import Platform, ResolvedMedia
from .bilibili import parse_bilibili
from .twitter import parse_twitter
from .weibo import parse_weibo
from .xiaohongshu import parse_xiaohongshu


async def parse_platform_url(
    platform: Platform,
    url: str,
    settings: Settings,
) -> ResolvedMedia:
    if platform is Platform.BILIBILI:
        return await parse_bilibili(url, settings)
    if platform is Platform.TWITTER:
        return await parse_twitter(url, settings)
    if platform is Platform.XIAOHONGSHU:
        return await parse_xiaohongshu(url, settings)
    if platform is Platform.WEIBO:
        return await parse_weibo(url, settings)
    raise ValueError(f"Unsupported platform: {platform}")
