from __future__ import annotations

import asyncio
import re
from datetime import datetime
from typing import Any

import httpx

OPEN_API_URL = "https://kqhub.win/v1/open"
OPEN_API_TIMEOUT = 12.0
PLAYER_PATH = re.compile(
    r"v1/players/([0-9]+)(|/status|/career(?:/history)?|/standings(?:/[0-9]+)?)"
)
OBJECT = dict[str, Any]
MATCH_STATS = {
    "kill_num": "kills",
    "dead_num": "deaths",
    "assists_num": "assists",
    "damage": "damage",
}


class OpenAPIUnavailable(Exception):
    pass


class OpenAPIPrivate(Exception):
    pass


def obj(value: Any) -> OBJECT:
    return value if isinstance(value, dict) else {}


def rows(value: Any) -> list[OBJECT]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise OpenAPIUnavailable()
    return value


def resource_id(value: Any) -> int | None:
    value = obj(value).get("id") if isinstance(value, dict) else value
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    return None


def resource_ids(value: Any) -> list[int]:
    return [
        identifier for item in rows(value or []) if (identifier := resource_id(item)) is not None
    ]


def timestamp(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value).timestamp())
        except (ValueError, OverflowError, OSError):
            pass
    return None


def alias(data: OBJECT, fields: dict[str, str]) -> OBJECT:
    return {
        target: data[source] for target, source in fields.items() if data.get(source) is not None
    }


class OpenAPI:
    def __init__(
        self, key: str, timeout: float, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.timeout = min(timeout, OPEN_API_TIMEOUT)
        self.http = httpx.AsyncClient(
            base_url=OPEN_API_URL + "/",
            headers={"Authorization": f"Bearer {key}"},
            timeout=self.timeout,
            trust_env=False,
            transport=transport,
        )

    @staticmethod
    def supports(path: str) -> bool:
        return (
            path in ("v1/career/seasons", "v1/friends/search")
            or PLAYER_PATH.fullmatch(path) is not None
        )

    async def check_health(self) -> None:
        try:
            async with asyncio.timeout(min(self.timeout, 5.0)):
                self._payload(await self.http.get("me"), data=True)
        except (TimeoutError, httpx.HTTPError, ValueError, OpenAPIPrivate) as exc:
            raise OpenAPIUnavailable() from exc

    @staticmethod
    def _payload(response: httpx.Response, *, data: bool = False) -> OBJECT:
        payload = response.json()
        if response.status_code == 403 and obj(payload).get("code") == "PLAYER_PRIVATE":
            raise OpenAPIPrivate()
        response.raise_for_status()
        if data:
            payload = obj(payload).get("data")
        if not isinstance(payload, dict):
            raise OpenAPIUnavailable()
        return payload

    async def _get(self, path: str, **params: int | str) -> OBJECT:
        try:
            async with asyncio.timeout(self.timeout):
                response = await self.http.get(path, params=params)
                if response.status_code != 202:
                    return self._payload(response, data=True)
                operation = self._payload(response).get("operation_id")
                if not isinstance(operation, str) or not re.fullmatch(
                    r"[A-Za-z0-9_-]{1,128}", operation
                ):
                    raise OpenAPIUnavailable()
                # Derive the documented paths on this origin so the Bearer key stays on KQHub.
                operation_path = f"operations/{operation}"
                while True:
                    delay = response.headers.get("Retry-After", "1")
                    await asyncio.sleep(
                        max(1, int(delay)) if delay.isascii() and delay.isdecimal() else 1
                    )
                    response = await self.http.get(operation_path)
                    payload = self._payload(response)
                    state = payload.get("status", obj(payload.get("data")).get("status"))
                    if response.status_code == 202:
                        continue
                    if state != "complete":
                        raise OpenAPIUnavailable()
                    response = await self.http.get(operation_path + "/result")
                    if response.status_code != 202:
                        return self._payload(response, data=True)
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            raise OpenAPIUnavailable() from exc

    async def query(self, path: str, params: dict[str, int | str]) -> OBJECT | None:
        if path == "v1/career/seasons":
            return seasons(await self._get("seasons"))
        if path == "v1/friends/search":
            if "nick" in params:
                result = await self._get("players", q=params["nick"])
                return {"friends": [profile(item) for item in rows(result.get("items"))]}
            player_id = str(params["player_id"])
            return {"friends": [profile(await self._get(f"players/{player_id}"), player_id)]}
        match = PLAYER_PATH.fullmatch(path)
        if match is None:
            return None
        player_id, suffix = match.groups()
        endpoint = f"players/{player_id}"
        if suffix == "":
            return {"friend": profile(await self._get(endpoint), player_id)}
        if suffix == "/status":
            data = await self._get(endpoint + "/status")
            check_id(data.get("player_id"), player_id)
            return {
                "friend": {
                    "player_id": player_id,
                    "online_status": resource_id(data.get("online_status")),
                    "battle_start_time": timestamp(data.get("battle_started_at")),
                    "battle_scores": data.get("battle_scores"),
                }
            }
        if suffix in ("/career", "/career/history"):
            data = await self._get(endpoint + "/career", **params)
            check_id(data.get("player_id"), player_id)
            result = career(data, player_id)
            if suffix == "/career/history":
                if result["season_id"] != params.get("season_id"):
                    raise OpenAPIUnavailable()
                return result
            if data.get("is_current") is not True:
                raise OpenAPIUnavailable()
            return {"career_info": result}
        if suffix == "/standings" and "index" in params:
            filters = {key: value for key, value in params.items() if key != "index" and value != 0}
            data = await self._get(endpoint + "/matches", page=params["index"], **filters)
            return standings(data, player_id)
        match = re.fullmatch(r"/standings/([0-9]+)", suffix)
        if match is not None:
            room_id = match[1]
            data = await self._get(f"matches/{room_id}", player_id=player_id)
            return match_detail(data, player_id, room_id)
        return None


def check_id(value: Any, expected: str) -> None:
    if str(value) != expected:
        raise OpenAPIUnavailable()


def profile(data: OBJECT, expected_id: str | None = None) -> OBJECT:
    player_id = str(data.get("id", data.get("player_id", "")))
    nick = data.get("nickname", data.get("nick"))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", player_id) or not isinstance(nick, str) or not nick:
        raise OpenAPIUnavailable()
    if expected_id is not None:
        check_id(player_id, expected_id)
    rank, leisure = obj(data.get("rank")), obj(data.get("leisure_rank"))
    appearance = obj(data.get("appearance"))
    return {
        "player_id": player_id,
        "nick": nick,
        "level": data.get("level"),
        "icon": resource_id(data.get("avatar", appearance.get("avatar"))),
        "rank": resource_id(rank.get("division")),
        "grade_score": rank.get("score"),
        "leisure_rank": resource_id(leisure.get("division")),
        "leisure_score": leisure.get("score"),
        "online_status": resource_id(data.get("online_status")),
        "freq_roles": resource_ids(data.get("favorite_roles")),
    }


def seasons(data: OBJECT) -> OBJECT:
    if "current_season" not in data:
        raise OpenAPIUnavailable()
    current = resource_id(data["current_season"])
    if data["current_season"] is not None and not current:
        raise OpenAPIUnavailable()
    now = datetime.now().timestamp()
    catalog = []
    for row in rows(data.get("items")):
        season_id = resource_id(row.get("id"))
        start, end = timestamp(row.get("starts_at")), timestamp(row.get("ends_at"))
        if not season_id or start is None or end is None or not isinstance(row.get("name"), str):
            raise OpenAPIUnavailable()
        catalog.append(
            {
                "season_id": season_id,
                "season_type": 1,
                "name": row["name"],
                "begin_time": start,
                "end_time": end,
                "available": start <= now or season_id == current,
                "is_current": season_id == current,
            }
        )
    return {"current_main_season_id": current, "seasons": catalog}


def career(data: OBJECT, player_id: str) -> OBJECT:
    stats = obj(data.get("stats"))
    player = {
        "player_id": player_id,
        "laud": data.get("likes"),
        **alias(
            stats,
            {
                "total_games": "games",
                "win_games": "wins",
                "mvp_count": "mvp_count",
            },
        ),
    }
    result = {
        "player_id": player_id,
        "player": player,
        "season_id": resource_id(data.get("season")),
        "clan_show_info": {"clan_name": obj(data.get("clan")).get("name")},
        "freq_roles": resource_ids(data.get("favorite_roles")),
        "battle_infos": [],
        "role_employs": [],
    }
    for key, prefix in (
        ("current_rank", "cur"),
        ("final_rank", "final"),
        ("season_best_rank", "top"),
    ):
        rank = obj(data.get(key))
        result[f"{prefix}_seg"] = resource_id(rank.get("division"))
        result.update(
            alias(
                rank,
                {
                    f"{prefix}_stars": "stars",
                    f"{prefix}_division_score": "score",
                    f"{prefix}_rank_pos": "position",
                },
            )
        )
    historical = obj(data.get("historical_best_rank"))
    result["his_top_rank"] = resource_id(historical.get("division"))
    result["his_top_rank_season"] = resource_id(historical.get("season"))
    leisure = obj(data.get("leisure_rank"))
    result["cur_leisure_rank"] = resource_id(leisure.get("division"))
    result["cur_leisure_score"] = leisure.get("score")
    for mode in rows(data.get("modes") or []):
        result["battle_infos"].append(
            {
                "game_mode": resource_id(obj(mode.get("mode")).get("game")),
                **alias(
                    obj(mode.get("stats")),
                    {
                        "round": "games",
                        "total_win_count": "wins",
                        "total_kill": "kills",
                        "ave_kill": "average_kills",
                        "ave_damage": "average_damage",
                        "round_ave_damage": "round_ave_damage",
                        "win_rate": "win_rate",
                        "k_d": "kd",
                    },
                ),
            }
        )
    for role in rows(data.get("roles") or []):
        result["role_employs"].append(
            {
                "role_id": resource_id(role.get("role")),
                "game_mode": resource_id(obj(role.get("mode")).get("game")),
                **alias(obj(role.get("stats")), {"count": "games", "pure_win_rate": "win_rate"}),
            }
        )
    return result


def standings(data: OBJECT, player_id: str) -> OBJECT:
    titles = []
    for item in rows(data.get("items")):
        room_id = str(item.get("room_id", item.get("id", "")))
        if not re.fullmatch(r"[0-9]{1,20}", room_id):
            raise OpenAPIUnavailable()
        row = {
            "room_id": room_id,
            "time": timestamp(item.get("played_at", item.get("time"))),
            "map_id": resource_id(item.get("map_id", item.get("map"))),
            "role_id": resource_id(item.get("role_id", item.get("role"))),
        }
        row.update(
            alias(
                item,
                {
                    "fight_time": "duration",
                    "my_team": "team",
                    "result": "result",
                    "scores": "score",
                },
            )
        )
        row.update(alias(obj(item.get("stats")) or item, MATCH_STATS))
        mode = item.get("mode")
        if isinstance(mode, list):
            mode = dict(zip(("game", "play", "room"), mode, strict=False))
        for key, short in (
            ("game_mode", "game"),
            ("play_mode", "play"),
            ("room_mode_type", "room"),
        ):
            value = resource_id(item.get(key, obj(mode).get(short)))
            if value is not None:
                row[key] = value
        rank = item.get("rank")
        if isinstance(rank, list) and len(rank) == 2 and all(type(score) is int for score in rank):
            row["old_division_score"], row["divison_score"] = rank
        titles.append(row)
    if "next_url" not in data or (data["next_url"] and len(titles) != 20) or len(titles) > 20:
        raise OpenAPIUnavailable()
    # The live endpoint can omit a next link even when the next numbered page has data.
    return {"player_id": player_id, "titles": titles}


def match_detail(data: OBJECT, player_id: str, room_id: str) -> OBJECT:
    summary = obj(data.get("summary"))
    check_id(data.get("room_id", data.get("id", summary.get("room_id"))), room_id)
    check_id(data.get("player_id"), player_id)
    players, stats = obj(data.get("players")), obj(data.get("stats"))
    if player_id not in players:
        raise OpenAPIUnavailable()
    team_by_player = {}
    for team in rows(data.get("teams")):
        team_id = resource_id(team.get("id"))
        members = team.get("players")
        if team_id is None or not isinstance(members, list):
            raise OpenAPIUnavailable()
        for member in members:
            member = str(member)
            if member in team_by_player:
                raise OpenAPIUnavailable()
            team_by_player[member] = team_id
    result = []
    for identifier, player in players.items():
        if not isinstance(player, dict) or identifier not in team_by_player:
            raise OpenAPIUnavailable()
        performance = obj(stats.get(identifier))
        result.append(
            {
                "player_id": identifier,
                "team_id": team_by_player[identifier],
                "nick": player.get("nick", player.get("nickname")),
                "icon": resource_id(player.get("avatar")),
                "final_role_id": resource_id(performance.get("final_role")),
                "mvp": performance.get("mvp"),
                "smvp": performance.get("svp"),
                **alias(obj(performance.get("stats")), {**MATCH_STATS, "scores": "score"}),
            }
        )
    return {"room_id": room_id, "standings": {"players": result}}
