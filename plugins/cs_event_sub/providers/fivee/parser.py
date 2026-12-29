"""5EPlay JSON 接口字段映射（纯函数）。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pytz
from nonebot import logger

from plugins.cs_event_sub.models import (
    EventInfo,
    EventMatchesMeta,
    EventMatchesPage,
    HalfScore,
    MapStats,
    MatchInfo,
    MatchStats,
    MatchTimeHint,
    PlayerStats,
    ResultInfo,
)
from plugins.cs_event_sub.providers.common import is_date_ongoing

BIG_EVENT_DIRECT_GRADES = frozenset({"1", "7", "2"})  # Major / S+ / S级
BIG_EVENT_A_GRADE = "3"  # A级：仅保留奖金 >= 50 万美元
BIG_EVENT_A_MIN_PRIZE_USD = 500_000

USD_AMOUNT_PATTERN = re.compile(r"\$\s*([\d,]+)")


def _strip_prefix(raw_id: Any, prefixes: tuple[str, ...]) -> str:
    text = str(raw_id or "").strip()
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


def _parse_usd_prize(bonus: str) -> int:
    amounts = [
        int(match.replace(",", ""))
        for match in USD_AMOUNT_PATTERN.findall(bonus or "")
    ]
    return max(amounts, default=0)


def _parse_unix_seconds(raw_ts: Any, tz: pytz.BaseTzInfo) -> datetime | None:
    text = str(raw_ts or "").strip()
    if not text or not text.isdigit() or text == "0":
        return None
    try:
        return datetime.fromtimestamp(int(text), tz)
    except (ValueError, OSError):
        logger.warning(f"[5EPlay] 无效时间戳: {raw_ts!r}")
        return None


def _is_decided_team(info: dict[str, Any]) -> bool:
    team_id = str(info.get("id") or "").strip()
    name = str(info.get("disp_name") or "").strip()
    return bool(team_id) and bool(name) and name.upper() != "TBD"


def _classify_stage(
    tt_stage: str, round_name: str, stage_desc: str
) -> tuple[bool, bool]:
    """返回 (is_grand_final, is_third_place)。只对淘汰赛轮次名做精确匹配。"""
    stage = tt_stage.strip()
    if stage != "淘汰赛":
        return False, False
    label = round_name.strip() or stage_desc.strip().removeprefix(stage).strip()
    return label in {"决赛", "总决赛"}, label == "季军赛"


def _format_adr(raw_adr: Any) -> str:
    text = str(raw_adr or "").strip()
    if not text:
        return "-"
    try:
        return f"{float(text):.1f}"
    except ValueError:
        return text


def _parse_player(raw: dict[str, Any], team: str) -> PlayerStats:
    return PlayerStats(
        id=_strip_prefix(raw.get("id", ""), ("csgo_pl_", "hltv_player_")),
        nickname=str(raw.get("name") or "").strip(),
        team=team,
        kills=str(raw.get("kill") or "0"),
        deaths=str(raw.get("death") or "0"),
        adr=_format_adr(raw.get("adr")),
        kast=str(raw.get("kast") or "-"),
        rating=str(raw.get("rating") or "-"),
        swing=str(raw.get("swing") or "-"),
        country=str(raw.get("country_logo") or "").strip(),
        country_name="",
    )


def _rating_sort_key(player: PlayerStats) -> float:
    try:
        return float(player.rating)
    except ValueError:
        return -1.0


def _parse_players(
    t1_raw: list[dict[str, Any]] | None, t2_raw: list[dict[str, Any]] | None
) -> list[PlayerStats]:
    t1 = sorted(
        (_parse_player(p, "team1") for p in (t1_raw or [])[:5]),
        key=_rating_sort_key,
        reverse=True,
    )
    t2 = sorted(
        (_parse_player(p, "team2") for p in (t2_raw or [])[:5]),
        key=_rating_sort_key,
        reverse=True,
    )
    return t1 + t2


def _parse_halves(t1: dict[str, Any], t2: dict[str, Any]) -> list[HalfScore]:
    halves: list[HalfScore] = []
    for score_key, role_key in (
        ("fh_score", "fh_role"),
        ("sh_score", "sh_role"),
        ("ot_score", "ot_role"),
    ):
        s1 = str(t1.get(score_key) or "").strip()
        s2 = str(t2.get(score_key) or "").strip()
        if not s1 or not s2:
            continue
        if score_key == "ot_score" and s1 == "0" and s2 == "0":
            continue
        side = str(t1.get(role_key) or "").strip().lower()
        if side not in ("ct", "t"):
            side = ""
        halves.append(HalfScore(score1=s1, score2=s2, team1_side=side))
    return halves


def _parse_vetos(
    bp_items: list[dict[str, Any]] | None, team1: str, team2: str
) -> list[str]:
    """转为 render.py:_veto_steps() 识别的标准英文步骤文本。"""
    vetos: list[str] = []
    for index, item in enumerate(bp_items or [], start=1):
        map_name = str(item.get("map_name") or "").strip()
        bp_type = str(item.get("bp_type") or "").strip().lower()
        if not map_name:
            continue
        if bp_type == "left":
            vetos.append(f"{index}. {map_name} was left over")
            continue
        side = str(item.get("team_side") or "").strip().lower()
        team = team1 if side == "t1" else team2 if side == "t2" else ""
        if not team:
            continue
        if bp_type == "ban":
            vetos.append(f"{index}. {team} removed {map_name}")
        elif bp_type == "pick":
            vetos.append(f"{index}. {team} picked {map_name}")
    return vetos


def parse_big_events(data: Any) -> list[EventInfo]:
    """解析 csgo_event_list_v1 响应并按分级与奖金筛选一线大赛。"""
    items = (data or {}).get("items") or []
    events: list[EventInfo] = []
    for item in items:
        basic = item.get("basic_info") or {}
        status = str(basic.get("status") or "").strip().lower()
        if status not in ("live", "upcoming"):
            continue
        grade = str(basic.get("grade") or "").strip()
        bonus = str(basic.get("bonus") or "").strip()
        if grade in BIG_EVENT_DIRECT_GRADES:
            pass
        elif grade == BIG_EVENT_A_GRADE:
            if _parse_usd_prize(bonus) < BIG_EVENT_A_MIN_PRIZE_USD:
                continue
        else:
            continue

        event_id = _strip_prefix(basic.get("id", ""), ("csgo_tt_",))
        title = (
            str(basic.get("disp_name") or "").strip()
            or str(basic.get("name_zh") or "").strip()
            or str(basic.get("name_en") or "").strip()
        )
        start_date = str(basic.get("start_time") or "")[:10]
        end_date = str(basic.get("end_time") or "")[:10]
        if not event_id or not title or len(start_date) != 10 or len(end_date) != 10:
            logger.warning(f"[5EPlay] 跳过不完整赛事项: {basic!r}")
            continue

        events.append(
            EventInfo(
                id=event_id,
                title=title,
                start_date=start_date,
                end_date=end_date,
                prize=bonus,
                location=str(basic.get("city_name") or "").strip(),
                logo=str(basic.get("logo") or "").strip(),
                is_ongoing=(status == "live"),
            )
        )

    events.sort(key=lambda e: (not e.is_ongoing, e.start_date, e.id))
    logger.debug(f"[5EPlay] 获取到 {len(events)} 个大型赛事")
    return events


def parse_event_info(
    data: Any,
    event_id: str,
    tz: pytz.BaseTzInfo,
    *,
    event_title: str = "",
) -> EventInfo:
    """解析赛事 introduction 响应。"""
    basic = (data or {}).get("basic") or {}
    title = (
        str(basic.get("name_zh") or "").strip()
        or str(basic.get("tt_name_show") or "").strip()
        or str(basic.get("name_en") or "").strip()
        or event_title
    )
    start_date = str(basic.get("start_time") or "")[:10]
    end_date = str(basic.get("end_time") or "")[:10]
    if not title or len(start_date) != 10 or len(end_date) != 10:
        raise ValueError(f"5EPlay 赛事 {event_id} 详情缺少标题或日期")

    status = str(basic.get("status") or "").strip().lower()
    ongoing = (
        status == "live"
        if status in ("live", "upcoming", "past")
        else is_date_ongoing(start_date, end_date, tz)
    )
    return EventInfo(
        id=event_id,
        title=title,
        start_date=start_date,
        end_date=end_date,
        prize=str(basic.get("bonus") or "").strip(),
        location=str(basic.get("city_name") or "").strip(),
        logo=str(basic.get("logo") or "").strip(),
        is_ongoing=ongoing,
        mvp=None,
    )


def parse_event_matches(
    raw_matches: list[dict[str, Any]],
    event_id: str,
    tz: pytz.BaseTzInfo,
    *,
    include_partial_tbd: bool = False,
) -> EventMatchesPage:
    """从 event_session_list 提取直播中与未开始的比赛及时间提示。"""
    matches: list[MatchInfo] = []
    hints: list[MatchTimeHint] = []

    for item in raw_matches:
        mc_info = item.get("mc_info") or {}
        state = item.get("state") or {}
        status = str(state.get("status") or "").strip()
        if status not in ("0", "1"):
            continue

        match_id = _strip_prefix(mc_info.get("id", ""), ("csgo_mc_",))
        if not match_id:
            continue

        is_live = status == "1"
        start_time = _parse_unix_seconds(mc_info.get("plan_ts"), tz)
        t1_info = mc_info.get("t1_info") or {}
        t2_info = mc_info.get("t2_info") or {}
        t1_decided = _is_decided_team(t1_info)
        t2_decided = _is_decided_team(t2_info)
        decided = t1_decided and t2_decided

        hints.append(
            MatchTimeHint(
                match_id=match_id,
                start_time=start_time,
                is_live=is_live,
                is_tbd=not decided,
            )
        )
        if not decided and not (include_partial_tbd and (t1_decided or t2_decided)):
            continue

        team1 = str(t1_info.get("disp_name") or "").strip() or "TBD"
        team2 = str(t2_info.get("disp_name") or "").strip() or "TBD"
        star_raw = str(mc_info.get("star") or "").strip()
        is_grand_final, is_third_place = _classify_stage(
            str(mc_info.get("tt_stage") or ""),
            str(mc_info.get("round_name") or ""),
            str(mc_info.get("tt_stage_desc") or ""),
        )
        matches.append(
            MatchInfo(
                id=match_id,
                start_time=start_time,
                team1=team1,
                team2=team2,
                team1_id=(
                    _strip_prefix(t1_info.get("id", ""), ("csgo_tm_", "hltv_team_"))
                    if t1_decided
                    else ""
                ),
                team2_id=(
                    _strip_prefix(t2_info.get("id", ""), ("csgo_tm_", "hltv_team_"))
                    if t2_decided
                    else ""
                ),
                team1_logo=str(t1_info.get("logo") or "").strip() if t1_decided else "",
                team2_logo=str(t2_info.get("logo") or "").strip() if t2_decided else "",
                maps=str(mc_info.get("format") or "").strip(),
                rating=int(star_raw) if star_raw.isdigit() else 0,
                is_live=is_live,
                is_grand_final=is_grand_final,
                is_third_place=is_third_place,
            )
        )

    matches.sort(
        key=lambda m: (
            not m.is_live,
            m.start_time.timestamp() if m.start_time else float("inf"),
            m.id,
        )
    )
    logger.debug(f"[5EPlay] event={event_id} matches={len(matches)} hints={len(hints)}")
    return EventMatchesPage(matches, hints, EventMatchesMeta())


def parse_event_results(
    raw_matches: list[dict[str, Any]],
    event_id: str,
    tz: pytz.BaseTzInfo,
    *,
    max_results: int = 20,
) -> list[ResultInfo]:
    """从 event_session_list 提取已结束赛果。"""
    finished: list[tuple[int, ResultInfo]] = []

    for item in raw_matches:
        mc_info = item.get("mc_info") or {}
        state = item.get("state") or {}
        if str(state.get("status") or "").strip() != "2":
            continue

        match_id = _strip_prefix(mc_info.get("id", ""), ("csgo_mc_",))
        t1_info = mc_info.get("t1_info") or {}
        t2_info = mc_info.get("t2_info") or {}
        team1 = str(t1_info.get("disp_name") or "").strip()
        team2 = str(t2_info.get("disp_name") or "").strip()
        if not match_id or not team1 or not team2:
            continue

        fmt_num = str(mc_info.get("format") or "").strip()
        score1 = str(state.get("t1_score") or "").strip()
        score2 = str(state.get("t2_score") or "").strip()
        fmt_label = f"bo{fmt_num}" if fmt_num else ""

        # BO1 对齐 HLTV 契约：结果页显示首图回合比分与地图名。
        if fmt_num == "1":
            bouts = state.get("bout_states") or []
            if bouts:
                first = bouts[0]
                b_s1 = str(first.get("t1_score") or "").strip()
                b_s2 = str(first.get("t2_score") or "").strip()
                if b_s1.isdigit() and b_s2.isdigit():
                    score1, score2 = b_s1, b_s2
                if map_name := str(first.get("map_name") or "").strip():
                    fmt_label = map_name

        if not (score1.isdigit() and score2.isdigit()):
            continue

        dt = _parse_unix_seconds(mc_info.get("plan_ts"), tz)
        sort_ts = int(dt.timestamp()) if dt else 0
        finished.append(
            (
                sort_ts,
                ResultInfo(
                    id=match_id,
                    date=dt.date().isoformat() if dt else "",
                    team1=team1,
                    team2=team2,
                    score1=score1,
                    score2=score2,
                    team1_logo=str(t1_info.get("logo") or "").strip(),
                    team2_logo=str(t2_info.get("logo") or "").strip(),
                    format=fmt_label,
                ),
            )
        )

    finished.sort(key=lambda pair: (pair[0], pair[1].id), reverse=True)
    results = [item for _, item in finished[:max_results]]
    logger.debug(
        f"[5EPlay][RESULTS] event={event_id} count={len(results)} max_results={max_results}"
    )
    return results


def parse_match_stats(
    data: Any,
    match_id: str,
    tz: pytz.BaseTzInfo,
    *,
    team1: str = "",
    team2: str = "",
    event_title: str = "",
) -> MatchStats:
    """解析单场比赛详细数据（总数据 + 单图数据 + BP）。"""
    match = (data or {}).get("match") or {}
    mc_info = match.get("mc_info") or {}
    global_state = match.get("global_state") or {}
    tt_info = match.get("tt_info") or {}

    t1_info = mc_info.get("t1_info") or {}
    t2_info = mc_info.get("t2_info") or {}
    team1 = team1 or str(t1_info.get("disp_name") or "").strip()
    team2 = team2 or str(t2_info.get("disp_name") or "").strip()
    if not team1 or not team2:
        raise ValueError(f"5EPlay 比赛 {match_id} 缺少队伍信息")

    status_code = str(global_state.get("status") or "").strip()
    status = {"2": "Match over", "1": "LIVE", "0": "未开始"}.get(status_code, "未开始")
    fmt_num = str(mc_info.get("format") or "").strip()
    format_line = f"Best of {fmt_num}" if fmt_num else ""
    stage = (
        str(mc_info.get("tt_stage_desc") or "").strip()
        or str(mc_info.get("tt_stage") or "").strip()
    )
    is_grand_final, is_third_place = _classify_stage(
        str(mc_info.get("tt_stage") or ""),
        str(mc_info.get("round_name") or ""),
        str(mc_info.get("tt_stage_desc") or ""),
    )
    dt = _parse_unix_seconds(mc_info.get("plan_ts"), tz)
    match_date = dt.date().isoformat() if dt else ""
    event_name = (
        event_title
        or str(tt_info.get("disp_name") or "").strip()
        or str(tt_info.get("name_zh") or "").strip()
        or str(tt_info.get("name_en") or "").strip()
    )

    maps: list[MapStats] = []
    map_stats_details: dict[str, list[PlayerStats]] = {}
    for bout in match.get("bouts_state") or []:
        map_name = str(bout.get("map_name") or "").strip()
        if not map_name or map_name.upper() == "TBA":
            continue

        bout_status = str(bout.get("status") or "").strip()
        t1_stats = bout.get("t1_stats") or {}
        t2_stats = bout.get("t2_stats") or {}
        raw_s1 = str(t1_stats.get("all_score") or "").strip()
        raw_s2 = str(t2_stats.get("all_score") or "").strip()
        if bout_status == "-1" or not (raw_s1.isdigit() and raw_s2.isdigit()):
            map_s1, map_s2 = "-", "-"
            halves: list[HalfScore] = []
        else:
            map_s1, map_s2 = raw_s1, raw_s2
            halves = _parse_halves(t1_stats, t2_stats)

        pick_by = {
            "t1_pick": "team1",
            "t2_pick": "team2",
        }.get(str(bout.get("bp_act") or "").strip().lower(), "")

        maps.append(
            MapStats(
                map_name=map_name,
                pick_by=pick_by,
                score_team1=map_s1,
                score_team2=map_s2,
                stats_id=str(bout.get("bout_num") or "").strip(),
                halves=halves,
                image=str(bout.get("map_bgm") or "").strip(),
            )
        )
        if bout_status == "2":
            t1_pr = bout.get("t1_pr_stats") or []
            t2_pr = bout.get("t2_pr_stats") or []
            if t1_pr and t2_pr:
                map_stats_details[map_name] = _parse_players(t1_pr, t2_pr)

    score1 = str(global_state.get("t1_score") or "").strip()
    score2 = str(global_state.get("t2_score") or "").strip()
    if not score1.isdigit():
        score1 = "0"
    if not score2.isdigit():
        score2 = "0"

    # BO1 统一用首图回合比分作为总比分，对齐 HLTV 与 handler 终局校验。
    if (
        fmt_num == "1"
        and maps
        and maps[0].score_team1.isdigit()
        and maps[0].score_team2.isdigit()
    ):
        score1, score2 = maps[0].score_team1, maps[0].score_team2

    players = _parse_players(
        global_state.get("t1_player_stats"),
        global_state.get("t2_player_stats"),
    )
    vetos = _parse_vetos(global_state.get("bp_map_item"), team1, team2)

    logger.debug(
        f"[5EPlay][STATS] parse_ok match_id={match_id} maps={len(maps)} players={len(players)}"
    )
    return MatchStats(
        match_id=match_id,
        team1=team1,
        team2=team2,
        score1=score1,
        score2=score2,
        status=status,
        maps=maps,
        players=players,
        map_stats_details=map_stats_details,
        vetos=vetos,
        event=event_name,
        team1_logo=str(t1_info.get("logo") or "").strip(),
        team2_logo=str(t2_info.get("logo") or "").strip(),
        format_line=format_line,
        stage=stage,
        is_grand_final=is_grand_final,
        is_third_place=is_third_place,
        date=match_date,
    )
