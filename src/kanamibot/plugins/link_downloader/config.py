from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field

from kanamibot.core.paths import DATA_DIR

DEFAULT_TMP_DIR = DATA_DIR / "link_downloader" / "tmp"


class Settings(BaseModel):
    link_downloader_enabled: bool = True
    link_downloader_proxy: str = ""
    link_downloader_timeout: float = Field(default=45.0, ge=5.0, le=300.0)
    link_downloader_max_urls_per_message: int = Field(default=3, ge=1, le=10)
    link_downloader_max_images: int = Field(default=18, ge=1, le=50)
    link_downloader_max_image_mb: int = Field(default=20, ge=1, le=100)
    link_downloader_max_video_mb: int = Field(default=100, ge=1, le=500)
    link_downloader_bilibili_max_height: int = Field(default=1080, ge=360, le=2160)
    link_downloader_xhs_cookie: str = ""
    link_downloader_weibo_cookie: str = ""
    link_downloader_twitter_cookie: str = ""
    link_downloader_ytdlp_executable: str = "yt-dlp"
    link_downloader_ffmpeg_executable: str = "ffmpeg"
    link_downloader_tmp_dir: str = ""

    def resolved_tmp_dir(self) -> Path:
        raw = self.link_downloader_tmp_dir.strip()
        if not raw:
            return DEFAULT_TMP_DIR
        path = Path(raw)
        return path if path.is_absolute() else (DATA_DIR.parent / path)

    def resolved_proxy(self) -> str | None:
        for candidate in (
            self.link_downloader_proxy,
            os.getenv("LINK_DOWNLOADER_PROXY", ""),
            os.getenv("IMAGE_SEARCH_PROXY", ""),
            os.getenv("HTTPS_PROXY", ""),
            os.getenv("HTTP_PROXY", ""),
        ):
            cleaned = candidate.strip()
            if cleaned:
                return cleaned
        return None
