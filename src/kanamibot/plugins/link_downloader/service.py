from __future__ import annotations

import shutil
import uuid
from urllib.parse import urlparse

from nonebot.log import logger

from .config import Settings
from .downloader import download_media_item, download_with_ytdlp
from .extract import detect_platform
from .models import DownloadBatch, LinkDownloadError, MediaType
from .parsers import parse_platform_url
from .parsers.common import expand_short_url

SHORT_HOSTS_NEEDS_EXPAND = {
    "b23.tv",
    "bili2233.cn",
    "xhslink.com",
    "t.cn",
    "t.co",
}


def _needs_expand(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == domain or host.endswith(f".{domain}") for domain in SHORT_HOSTS_NEEDS_EXPAND)


class LinkDownloaderService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def resolve_and_download(self, raw_url: str) -> DownloadBatch | None:
        """Resolve a candidate URL and download media. Returns None if not a supported platform."""
        url = raw_url
        if _needs_expand(url):
            use_proxy = (urlparse(url).hostname or "").lower().endswith("t.co")
            url = await expand_short_url(url, self.settings, use_proxy=use_proxy)

        platform = detect_platform(url)
        if platform is None:
            return None

        resolved = await parse_platform_url(platform, url, self.settings)
        work_dir = self.settings.resolved_tmp_dir() / uuid.uuid4().hex
        work_dir.mkdir(parents=True, exist_ok=True)

        batch = DownloadBatch(
            platform=platform,
            source_url=resolved.source_url,
            title=resolved.title,
            author=resolved.author,
            notes=list(resolved.notes),
            work_dir=work_dir,
        )

        try:
            items = resolved.items
            if items:
                image_count = 0
                truncated_images = 0
                for idx, item in enumerate(items, start=1):
                    if item.media_type is MediaType.IMAGE:
                        if image_count >= self.settings.link_downloader_max_images:
                            truncated_images += 1
                            continue
                        image_count += 1
                    try:
                        downloaded = await download_media_item(item, work_dir, idx, self.settings)
                        batch.files.append(downloaded)
                    except Exception as exc:
                        logger.warning(
                            "[link_downloader] Failed to download {} item {}: {}",
                            platform.value,
                            item.url,
                            exc,
                        )
                        if item.media_type is MediaType.VIDEO and resolved.fallback_ytdlp_url:
                            batch.files.extend(
                                await download_with_ytdlp(
                                    resolved.fallback_ytdlp_url,
                                    work_dir,
                                    self.settings,
                                    use_proxy=resolved.fallback_use_proxy,
                                )
                            )
                        elif len(items) == 1:
                            raise LinkDownloadError(str(exc)) from exc
                        else:
                            batch.notes.append(f"第 {idx} 个资源下载失败：{exc}")

                if truncated_images > 0:
                    batch.notes.append(
                        f"图片超过单次上限 {self.settings.link_downloader_max_images} 张，"
                        f"已跳过其余 {truncated_images} 张。"
                    )
            elif resolved.fallback_ytdlp_url:
                batch.files.extend(
                    await download_with_ytdlp(
                        resolved.fallback_ytdlp_url,
                        work_dir,
                        self.settings,
                        use_proxy=resolved.fallback_use_proxy,
                    )
                )

            return batch
        except Exception:
            self.cleanup(batch)
            raise

    @staticmethod
    def cleanup(batch: DownloadBatch | None) -> None:
        if batch and batch.work_dir and batch.work_dir.exists():
            shutil.rmtree(batch.work_dir, ignore_errors=True)
