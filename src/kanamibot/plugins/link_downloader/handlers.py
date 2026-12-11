from __future__ import annotations

import asyncio

from nonebot import get_plugin_config, on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    Message,
    MessageEvent,
    MessageSegment,
    PrivateMessageEvent,
)
from nonebot.internal.matcher import Matcher
from nonebot.log import logger
from nonebot.params import CommandArg
from nonebot.permission import SUPERUSER

from .config import Settings
from .extract import extract_urls_from_message
from .models import DownloadBatch, LinkDownloadError, MediaType
from .service import LinkDownloaderService

settings = get_plugin_config(Settings)
service = LinkDownloaderService(settings)


async def _superuser_private(bot: Bot, event: MessageEvent) -> bool:
    return isinstance(event, PrivateMessageEvent) and await SUPERUSER(bot, event)


async def _auto_link_rule(event: MessageEvent) -> bool:
    if not settings.link_downloader_enabled:
        return False
    if not isinstance(event, PrivateMessageEvent):
        return False
    plaintext = event.get_plaintext().strip()
    if plaintext.startswith(("/", "#")):
        return False
    return bool(extract_urls_from_message(event.original_message))


async def _send_batch(matcher: Matcher, batch: DownloadBatch) -> None:
    for item in batch.files:
        if item.media_type is MediaType.IMAGE:
            data = await asyncio.to_thread(item.path.read_bytes)
            await matcher.send(MessageSegment.image(data))
        else:
            await matcher.send(MessageSegment.video(item.path.resolve()))
    if batch.notes:
        await matcher.send("\n".join(batch.notes))


async def _process_urls(
    matcher: Matcher,
    urls: list[str],
    *,
    notify_when_empty: bool,
) -> None:
    limited = urls[: settings.link_downloader_max_urls_per_message]
    sent_any = False
    errors: list[str] = []

    for url in limited:
        batch: DownloadBatch | None = None
        try:
            batch = await service.resolve_and_download(url)
            if batch is None:
                continue
            if not batch.files:
                if notify_when_empty:
                    errors.append(f"[{batch.platform.label}] 未检测到可下载的图片或视频资源。")
                continue
            await _send_batch(matcher, batch)
            sent_any = True
        except LinkDownloadError as exc:
            errors.append(str(exc))
        except Exception as exc:
            logger.exception("[link_downloader] Unexpected error processing {}", url)
            errors.append(f"链接处理失败：{exc}")
        finally:
            service.cleanup(batch)

    if errors:
        await matcher.send("\n".join(errors))
    elif notify_when_empty and not sent_any:
        await matcher.send("未检测到支持的 B站、小红书、推特/X 或微博链接。")


auto_link_matcher = on_message(
    rule=_auto_link_rule,
    permission=_superuser_private,
    priority=20,
    block=False,
)


@auto_link_matcher.handle()
async def handle_auto_link(matcher: Matcher, event: PrivateMessageEvent) -> None:
    urls = extract_urls_from_message(event.original_message)
    if not urls:
        return
    await _process_urls(matcher, urls, notify_when_empty=False)


download_command = on_command(
    "下载",
    aliases={"#下载", "dl", "#dl"},
    permission=_superuser_private,
    priority=5,
    block=True,
)


@download_command.handle()
async def handle_download_command(
    matcher: Matcher,
    event: PrivateMessageEvent,
    args: Message = CommandArg(),  # noqa: B008
) -> None:
    if not settings.link_downloader_enabled:
        await matcher.finish("链接下载功能已关闭。")

    urls = extract_urls_from_message(args)
    if not urls and event.reply is not None:
        urls = extract_urls_from_message(event.reply.message)
    if not urls:
        await matcher.finish("请附带或回复包含 B站、小红书、推特/X 或微博链接的消息。")

    await _process_urls(matcher, urls, notify_when_empty=True)
