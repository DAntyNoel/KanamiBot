"""Download images and videos from Bilibili, Xiaohongshu, Twitter/X, and Weibo links."""

from __future__ import annotations

from nonebot import get_driver
from nonebot.plugin import PluginMetadata

__plugin_meta__ = PluginMetadata(
    name="Link Downloader",
    description="识别 B站、小红书、推特/X、微博链接并下载其中的图片或视频发送（仅限超管私聊）。",
    usage=(
        "仅限超管私聊：\n"
        "直接发送或分享 B站 / 小红书 / 推特 / 微博链接或卡片，自动下载并发送图片或视频。\n"
        "也可发送：#下载 <链接>（或回复包含链接的消息发送 #下载）。"
    ),
)

try:
    get_driver()
except ValueError:
    pass
else:
    from . import handlers as handlers  # noqa: F401
