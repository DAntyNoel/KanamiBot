from __future__ import annotations

import httpx

from ..config import Settings

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/18.2 Mobile/15E148 Safari/604.1"
)


def create_http_client(
    settings: Settings,
    *,
    use_proxy: bool = False,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    merged_headers = {"User-Agent": DESKTOP_UA}
    if headers:
        merged_headers.update(headers)
    proxy = settings.resolved_proxy() if use_proxy else None
    return httpx.AsyncClient(
        headers=merged_headers,
        proxy=proxy,
        timeout=httpx.Timeout(settings.link_downloader_timeout, connect=15.0),
        follow_redirects=follow_redirects,
    )


async def expand_short_url(url: str, settings: Settings, *, use_proxy: bool = False) -> str:
    """Resolve short-link redirects while preserving query parameters."""
    async with create_http_client(
        settings,
        use_proxy=use_proxy,
        follow_redirects=True,
    ) as client:
        try:
            response = await client.get(url)
            return str(response.url)
        except httpx.HTTPError:
            return url


def normalize_http_url(url: str) -> str:
    cleaned = (url or "").strip()
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    return cleaned
