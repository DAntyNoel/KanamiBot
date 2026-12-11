from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Platform(StrEnum):
    BILIBILI = "bilibili"
    XIAOHONGSHU = "xiaohongshu"
    TWITTER = "twitter"
    WEIBO = "weibo"

    @property
    def label(self) -> str:
        return {
            Platform.BILIBILI: "B站",
            Platform.XIAOHONGSHU: "小红书",
            Platform.TWITTER: "推特/X",
            Platform.WEIBO: "微博",
        }[self]


class MediaType(StrEnum):
    IMAGE = "image"
    VIDEO = "video"


@dataclass(slots=True)
class MediaItem:
    media_type: MediaType
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    audio_url: str | None = None
    filename: str | None = None
    ext: str | None = None
    use_proxy: bool = False


@dataclass(slots=True)
class ResolvedMedia:
    platform: Platform
    source_url: str
    title: str = ""
    author: str = ""
    items: list[MediaItem] = field(default_factory=list)
    fallback_ytdlp_url: str | None = None
    fallback_use_proxy: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DownloadedFile:
    media_type: MediaType
    path: Path
    size_bytes: int


@dataclass(slots=True)
class DownloadBatch:
    platform: Platform
    source_url: str
    title: str
    author: str
    files: list[DownloadedFile] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    work_dir: Path | None = None


class LinkDownloadError(RuntimeError):
    """Raised when a supported link cannot be parsed or downloaded."""
