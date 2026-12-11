from __future__ import annotations

import asyncio
import mimetypes
import shutil
from pathlib import Path
from urllib.parse import urlparse

from nonebot.log import logger

from .config import Settings
from .models import DownloadedFile, LinkDownloadError, MediaItem, MediaType
from .parsers.common import create_http_client

CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".flv"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _guess_extension(
    url: str,
    content_type: str | None,
    media_type: MediaType,
    preferred_ext: str | None = None,
) -> str:
    if preferred_ext:
        return preferred_ext if preferred_ext.startswith(".") else f".{preferred_ext}"
    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime in CONTENT_TYPE_EXT:
            return CONTENT_TYPE_EXT[mime]
        guessed = mimetypes.guess_extension(mime)
        if guessed:
            return ".jpg" if guessed == ".jpe" else guessed
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in IMAGE_EXTENSIONS or suffix in VIDEO_EXTENSIONS:
        return suffix
    return ".mp4" if media_type is MediaType.VIDEO else ".jpg"


async def download_stream(
    url: str,
    dest_stem: Path,
    *,
    settings: Settings,
    media_type: MediaType,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    use_proxy: bool = False,
    preferred_ext: str | None = None,
) -> tuple[Path, int]:
    async with create_http_client(settings, use_proxy=use_proxy, headers=headers) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                size_mb = int(content_length) / (1024 * 1024)
                limit_mb = max_bytes / (1024 * 1024)
                raise LinkDownloadError(
                    f"文件体积约 {size_mb:.1f} MB，超过上限 {limit_mb:.0f} MB，已跳过。"
                )

            ext = _guess_extension(
                str(response.url),
                response.headers.get("Content-Type"),
                media_type,
                preferred_ext=preferred_ext,
            )
            dest = dest_stem.with_suffix(ext)
            dest.parent.mkdir(parents=True, exist_ok=True)

            total = 0
            try:
                with dest.open("wb") as file:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            limit_mb = max_bytes / (1024 * 1024)
                            raise LinkDownloadError(
                                f"文件体积超过上限 {limit_mb:.0f} MB，已中止下载。"
                            )
                        file.write(chunk)
            except Exception:
                dest.unlink(missing_ok=True)
                raise

            if total == 0:
                dest.unlink(missing_ok=True)
                raise LinkDownloadError("下载到空文件。")
            return dest, total


async def _mux_video_audio(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    settings: Settings,
) -> Path:
    ffmpeg = shutil.which(settings.link_downloader_ffmpeg_executable)
    if not ffmpeg:
        raise LinkDownloadError(
            f"未找到 ffmpeg（{settings.link_downloader_ffmpeg_executable}），无法合并音视频。"
        )
    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(output_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(
        proc.communicate(),
        timeout=max(settings.link_downloader_timeout, 60.0),
    )
    if proc.returncode != 0 or not output_path.exists():
        detail = stderr.decode("utf-8", errors="replace").strip().splitlines()
        reason = detail[-1] if detail else f"exit code {proc.returncode}"
        raise LinkDownloadError(f"ffmpeg 合并音视频失败：{reason}")
    return output_path


async def download_media_item(
    item: MediaItem,
    work_dir: Path,
    index: int,
    settings: Settings,
) -> DownloadedFile:
    if item.media_type is MediaType.IMAGE:
        max_bytes = settings.link_downloader_max_image_mb * 1024 * 1024
        path, size = await download_stream(
            item.url,
            work_dir / f"image_{index:02d}",
            settings=settings,
            media_type=MediaType.IMAGE,
            max_bytes=max_bytes,
            headers=item.headers,
            use_proxy=item.use_proxy,
            preferred_ext=item.ext,
        )
        return DownloadedFile(media_type=MediaType.IMAGE, path=path, size_bytes=size)

    max_video_bytes = settings.link_downloader_max_video_mb * 1024 * 1024
    if item.audio_url:
        video_path, _ = await download_stream(
            item.url,
            work_dir / f"video_{index:02d}_v",
            settings=settings,
            media_type=MediaType.VIDEO,
            max_bytes=max_video_bytes,
            headers=item.headers,
            use_proxy=item.use_proxy,
            preferred_ext=".m4s",
        )
        audio_path, _ = await download_stream(
            item.audio_url,
            work_dir / f"video_{index:02d}_a",
            settings=settings,
            media_type=MediaType.VIDEO,
            max_bytes=max_video_bytes,
            headers=item.headers,
            use_proxy=item.use_proxy,
            preferred_ext=".m4a",
        )
        merged_path = await _mux_video_audio(
            video_path,
            audio_path,
            work_dir / f"video_{index:02d}.mp4",
            settings,
        )
        video_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
        merged_size = merged_path.stat().st_size
        if merged_size > max_video_bytes:
            merged_path.unlink(missing_ok=True)
            raise LinkDownloadError(
                f"合并后视频体积 {merged_size / (1024 * 1024):.1f} MB，超过上限 "
                f"{settings.link_downloader_max_video_mb} MB。"
            )
        return DownloadedFile(media_type=MediaType.VIDEO, path=merged_path, size_bytes=merged_size)

    path, size = await download_stream(
        item.url,
        work_dir / f"video_{index:02d}",
        settings=settings,
        media_type=MediaType.VIDEO,
        max_bytes=max_video_bytes,
        headers=item.headers,
        use_proxy=item.use_proxy,
        preferred_ext=item.ext or ".mp4",
    )
    return DownloadedFile(media_type=MediaType.VIDEO, path=path, size_bytes=size)


async def download_with_ytdlp(
    url: str,
    work_dir: Path,
    settings: Settings,
    *,
    use_proxy: bool = False,
) -> list[DownloadedFile]:
    ytdlp = shutil.which(settings.link_downloader_ytdlp_executable)
    if not ytdlp:
        raise LinkDownloadError(
            f"未找到 yt-dlp（{settings.link_downloader_ytdlp_executable}），无法回退下载。"
        )

    work_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(work_dir / "ytdlp_%(autonumber)02d.%(ext)s")
    max_h = settings.link_downloader_bilibili_max_height
    cmd = [
        ytdlp,
        "--no-playlist",
        "--no-warnings",
        "--max-filesize",
        f"{settings.link_downloader_max_video_mb}M",
        "-f",
        f"bestvideo[height<={max_h}][ext=mp4]+bestaudio[ext=m4a]/best[height<={max_h}][ext=mp4]/best[ext=mp4]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        output_template,
    ]
    ffmpeg = shutil.which(settings.link_downloader_ffmpeg_executable)
    if ffmpeg:
        cmd.extend(["--ffmpeg-location", ffmpeg])
    if use_proxy and (proxy := settings.resolved_proxy()):
        cmd.extend(["--proxy", proxy])
    cmd.append(url)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(
            proc.communicate(),
            timeout=max(settings.link_downloader_timeout * 2, 120.0),
        )
    except TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise LinkDownloadError("yt-dlp 下载超时。") from exc

    if proc.returncode != 0:
        err_lines = stderr.decode("utf-8", errors="replace").strip().splitlines()
        reason = err_lines[-1] if err_lines else f"exit code {proc.returncode}"
        logger.warning("[link_downloader] yt-dlp failed for {}: {}", url, reason)
        raise LinkDownloadError(f"视频下载失败：{reason}")

    max_video_bytes = settings.link_downloader_max_video_mb * 1024 * 1024
    files: list[DownloadedFile] = []
    for path in sorted(work_dir.glob("ytdlp_*")):
        if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        size = path.stat().st_size
        if size == 0:
            continue
        if size > max_video_bytes:
            raise LinkDownloadError(
                f"视频体积 {size / (1024 * 1024):.1f} MB，超过上限 "
                f"{settings.link_downloader_max_video_mb} MB。"
            )
        files.append(DownloadedFile(media_type=MediaType.VIDEO, path=path, size_bytes=size))
    return files
