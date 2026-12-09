from __future__ import annotations

import asyncio
import json
import math
import os
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

from kanamibot.core.timing import timed

from .local_mux import DEFAULT_PORT, LocalMux, LocalMuxAuthError
from .query import QueryError, numeric_id

HEALTH_CHECK_ATTEMPTS = 5
HEALTH_RETRY_DELAY_SECONDS = 5
AUTH_FAILURE = "战绩 API 鉴权失败，请检查 STRINOVA_LOCAL_MUX_API_KEY。"
DEFAULT_AVATAR_URL_TEMPLATE = (
    "https://cdn.jsdelivr.net/gh/Celest151/StrinovaData@main/"
    "PaperMan/UI/Atlas/DynamicResource/IdCard/Appearance/T_Dynamic_IdCard_{icon}_icon.png"
)


class APIError(QueryError):
    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class ServiceUnavailable(APIError):
    def __init__(self) -> None:
        super().__init__("卡拉彼丘战绩服务暂不可用，全部查询功能已暂停，恢复后自动可用。")


class IdentityMismatch(APIError):
    pass


@dataclass(frozen=True)
class Settings:
    local_mux_port: int = DEFAULT_PORT
    timeout: float = 90.0
    browser_channel: str | None = None
    browser_executable: str | None = None
    avatar_url_template: str = DEFAULT_AVATAR_URL_TEMPLATE
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if type(self.local_mux_port) is not int or not 1 <= self.local_mux_port <= 65535:
            raise QueryError("STRINOVA_LOCAL_MUX_PORT 必须是 1–65535 的整数。")
        if not math.isfinite(self.timeout) or not 1 <= self.timeout <= 120:
            raise QueryError("API 超时必须为 1–120 秒。")
        if any(ord(char) < 32 or ord(char) > 126 for char in self.api_key):
            raise QueryError("STRINOVA_LOCAL_MUX_API_KEY 必须为不含控制字符的 ASCII 文本。")

    @classmethod
    def from_env(cls) -> Settings:
        try:
            return cls(
                local_mux_port=int(os.getenv("STRINOVA_LOCAL_MUX_PORT", str(DEFAULT_PORT))),
                timeout=float(os.getenv("STRINOVA_API_TIMEOUT", "90")),
                api_key=os.getenv("STRINOVA_LOCAL_MUX_API_KEY", ""),
                browser_channel=os.getenv("STRINOVA_BROWSER_CHANNEL") or None,
                browser_executable=os.getenv("STRINOVA_BROWSER_EXECUTABLE") or None,
                avatar_url_template=os.getenv("STRINOVA_AVATAR_URL_TEMPLATE")
                or DEFAULT_AVATAR_URL_TEMPLATE,
            )
        except ValueError as exc:
            raise QueryError(f"战绩查询配置无效：{exc}") from exc


class StrinovaClient:
    def __init__(self, settings: Settings) -> None:
        self._mux = LocalMux(settings.local_mux_port, settings.api_key)
        self.timeout = settings.timeout
        self.health_timeout = min(settings.timeout, 5.0)

    async def __aenter__(self) -> StrinovaClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._mux.aclose()

    @timed()
    async def check_health(self) -> None:
        for attempt in range(HEALTH_CHECK_ATTEMPTS):
            try:
                health = json.loads(await self._mux.health(self.health_timeout))
            except LocalMuxAuthError as exc:
                raise APIError(AUTH_FAILURE) from exc
            except (OSError, EOFError, ValueError):
                pass
            else:
                if isinstance(health, dict) and health.get("ok") is True and all(
                    health.get(flag) is not False
                    for flag in ("hooked", "lua_ready", "game_tick_seen")
                ):
                    return
            if attempt < HEALTH_CHECK_ATTEMPTS - 1:
                await asyncio.sleep(HEALTH_RETRY_DELAY_SECONDS * 2**attempt)
        raise ServiceUnavailable()

    @timed()
    async def get(
        self, path: str, *, allow_missing_code: bool = False, **params: int | str
    ) -> dict[str, Any]:
        await self.check_health()
        target = "/" + path.lstrip("/")
        if params:
            target += "?" + urlencode(params)
        try:
            status, body = await self._mux.query(target, self.timeout)
        except LocalMuxAuthError as exc:
            raise APIError(AUTH_FAILURE) from exc
        except TimeoutError as exc:
            raise APIError("API 请求超时，请稍后重试。") from exc
        except (OSError, EOFError) as exc:
            raise ServiceUnavailable() from exc
        if status == 401:
            raise APIError(AUTH_FAILURE)
        if status == 504:
            raise APIError("查询超时，后端服务无响应")
        if status == 503:
            detail = None
            with suppress(ValueError):
                payload = json.loads(body)
                detail = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(detail, dict) and detail.get("error_code") == "lobby_not_ready":
                raise APIError("游戏大厅尚未登录或正在重连，请进入大厅后重试。")
        if not 200 <= status < 300:
            raise APIError(f"API 返回 HTTP {status}。")
        try:
            envelope = json.loads(body)
        except ValueError as exc:
            raise APIError("API 返回了非 JSON 数据。") from exc
        if not isinstance(envelope, dict):
            raise APIError("API 数据结构不符合预期。")
        nested = envelope.get("data")
        raw_error = envelope.get("error") or (
            nested.get("error") if isinstance(nested, dict) else None
        )
        if isinstance(raw_error, str) and "career request is still pending" in raw_error:
            raise APIError("游戏内生涯请求仍在处理中，请稍后重试。")
        if envelope.get("ok") is not True:
            raise APIError("API 查询失败或服务端查询已过期，请稍后重试。")
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise APIError("API 数据结构不符合预期。")
        code = data.get("code")
        errors = {
            11: "游戏大厅连接暂未就绪，请稍后重试（业务代码 11）。",
            8603: "开启了隐私保护",
            8609: "不属于同一战区，无法查看对方战绩（业务代码 8609）。",
            8610: "查看过于频繁，请稍后重试（业务代码 8610）。",
            8611: "查看他人历史赛季的当日次数已满（业务代码 8611）。",
            8704: "回放文件版本不匹配（业务代码 8704）。",
        }
        if type(code) is int and code in errors:
            raise APIError(errors[code], code=code)
        if not (allow_missing_code and "code" not in data) and (type(code) is not int or code != 0):
            raise APIError(f"数据暂不可用或未公开（业务代码 {code}）。", code=code)
        return data

    @timed()
    async def me(self) -> dict:
        return await self.get("v1/me", allow_missing_code=True)

    @timed()
    async def personalization(self) -> dict:
        return await self.get("v1/me/personalization", allow_missing_code=True)

    @timed()
    async def icons(self) -> dict:
        return await self.get("v1/career/icons")

    @timed()
    async def seasons(self) -> dict:
        return await self.get("v1/career/seasons", allow_missing_code=True)

    @timed()
    async def replay(self, room_id: str) -> dict:
        room_id = numeric_id(room_id, "房间 ID")
        data = await self.get(f"v1/replays/{room_id}")
        if str(data.get("room_id")) != room_id:
            raise IdentityMismatch("录像房间 ID 与请求不一致。")
        url = data.get("download_url")
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            valid = parsed and parsed.scheme in ("http", "https") and parsed.hostname
        except ValueError:
            valid = False
        if not valid or parsed.username or parsed.password or any(char.isspace() for char in url):
            raise APIError("该对局未返回有效的录像下载地址。")
        return data

    @timed()
    async def search(self, *, nick: str | None = None, player_id: str | None = None) -> dict:
        if (nick is None) == (player_id is None):
            raise QueryError("搜索必须提供昵称或玩家 ID 中的一项。")
        params = (
            {"nick": nick}
            if nick is not None
            else {"player_id": numeric_id(player_id or "", "玩家 ID")}
        )
        return await self.get("v1/friends/search", **params)

    @timed()
    async def player(self, player_id: str, suffix: str = "", **params: int) -> dict:
        player_id = numeric_id(player_id, "玩家 ID")
        return await self.get(f"v1/players/{player_id}{suffix}", **params)

    @timed()
    async def profile(self, player_id: str) -> dict:
        return await self.player(player_id)

    @timed()
    async def status(self, player_id: str) -> dict:
        return await self.player(player_id, "/status")

    @timed()
    async def career(self, player_id: str) -> dict:
        return await self.player(player_id, "/career")

    @timed()
    async def card(self, player_id: str) -> dict:
        return await self.player(player_id, "/card")

    @timed()
    async def battle_data(self, player_id: str, season_id: int, season_type: int) -> dict:
        return await self.player(
            player_id, "/career/battle-data", season_id=season_id, season_type=season_type
        )

    @timed()
    async def history(self, player_id: str, season_id: int) -> dict:
        return await self.player(player_id, "/career/history", season_id=season_id)

    @timed()
    async def standings(
        self, player_id: str, index: int, game_mode: int, room_mode_type: int, play_mode: int
    ) -> dict:
        return await self.player(
            player_id,
            "/standings",
            index=index,
            game_mode=game_mode,
            room_mode_type=room_mode_type,
            play_mode=play_mode,
        )

    @timed()
    async def match(self, player_id: str, room_id: str) -> dict:
        return await self.player(player_id, f"/standings/{numeric_id(room_id, '房间 ID')}")
