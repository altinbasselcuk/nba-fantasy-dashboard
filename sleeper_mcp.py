import json
import time
import urllib.error
import urllib.request
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("sleeper-nba")

DEFAULT_USERNAME = "goldenstein3"
DEFAULT_LEAGUE_ID = "1415365306716622848"

_CACHE = {}
_PLAYERS_TTL_SECONDS = 3600  # 1 saat
_LEAGUE_TTL_SECONDS = 60  # 1 dakika
_NBA_TTL_SECONDS = 600  # 10 dakika
_SCHEDULE_TTL_SECONDS = 43200  # 12 saat


def _cache_get(key: str, ttl_seconds: float):
    entry = _CACHE.get(key)
    if not entry:
        return None
    ts, val = entry
    if (time.time() - ts) <= ttl_seconds:
        return val
    return None


def _cache_set(key: str, val):
    _CACHE[key] = (time.time(), val)
    return val


def _get_json(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} hatasi ({url})") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Ag/zaman asimi hatasi ({e.reason}) - {url}") from e
    except Exception as e:
        raise RuntimeError(f"JSON cekme hatasi ({e}) - {url}") from e


def _get_players():
    cached = _cache_get("sleeper_players_nba", _PLAYERS_TTL_SECONDS)
    if cached is not None:
        return cached
    data = _get_json("https://api.sleeper.app/v1/players/nba", timeout=30)
    return _cache_set("sleeper_players_nba", data)


def _get_league_bundle(username: str, league_id: str):
    key = f"league_bundle:{username}:{league_id}"
    cached = _cache_get(key, _LEAGUE_TTL_SECONDS)
    if cached is not None:
        return cached
    user = _get_json(f"https://api.sleeper.app/v1/user/{username}")
    league = _get_json(f"https://api.sleeper.app/v1/league/{league_id}")
    users = _get_json(f"https://api.sleeper.app/v1/league/{league_id}/users")
    rosters = _get_json(f"https://api.sleeper.app/v1/league/{league_id}/rosters")
    bundle = {
        "user": user,
        "league": league,
        "users": users,
        "rosters": rosters,
    }
    return _cache_set(key, bundle)


def _format_player(pid: str, players: dict) -> str:
    info = players.get(str(pid), {})
    full = (
        info.get("full_name")
        or f"{info.get('first_name', '')} {info.get('last_name', '')}".strip()
    )
    pos = "/".join(info.get("fantasy_positions") or [])
    team = info.get("team") or "FA"
    inj = info.get("injury_status")
    inj_str = f" [INJ: {inj}]" if inj else ""
    return f"{full or pid} ({pos or '-'}, {team}){inj_str}"


def _calc_custom_sleeper_fp(st: dict) -> float:
    pts = float(st.get("pts") or 0.0)
    reb = float(st.get("reb") or 0.0)
    ast = float(st.get("ast") or 0.0)
    stl = float(st.get("stl") or 0.0)
    blk = float(st.get("blk") or 0.0)
    to_val = float(st.get("to") if "to" in st else (st.get("tov") or 0.0))
    tpm = float(st.get("tpm") if "tpm" in st else (st.get("fg3m") or 0.0))
    dd = float(st.get("dd") or 0.0)
    td = float(st.get("td") or 0.0)
    b40 = float(st.get("bonus_pt_40p") or 0.0)
    b50 = float(st.get("bonus_pt_50p") or 0.0)
    tf = float(st.get("tf") or 0.0)
    ff = float(st.get("ff") or 0.0)

    total = (
        (pts * 0.50)
        + (reb * 1.00)
        + (ast * 1.00)
        + (stl * 2.00)
        + (blk * 2.00)
        + (to_val * -1.00)
        + (tpm * 0.50)
        + (dd * 1.00)
        + (td * 2.00)
        + (b40 * 2.00)
        + (b50 * 2.00)
        + (tf * -2.00)
        + (ff * -2.00)
    )
    return round(total, 2)


def _get_player_game_logs_df(season: str):
    cache_key = f"nba_player_game_logs:{season}"
    cached = _cache_get(cache_key, _NBA_TTL_SECONDS)
    if cached is not None:
        return cached
    from nba_api.stats.endpoints import playergamelogs

    logs = playergamelogs.PlayerGameLogs(season_nullable=season, timeout=60)
    df = logs.get_data_frames()[0]
    return _cache_set(cache_key, df)


def _get_dash_advanced_df(season: str, last_n_games=None):
    cache_key = f"nba_dash_adv:{season}:n={last_n_games}"
    cached = _cache_get(cache_key, _NBA_TTL_SECONDS)
    if cached is not None:
        return cached
    from nba_api.stats.endpoints import leaguedashplayerstats

    kwargs = {
        "season": season,
        "measure_type_detailed_defense": "Advanced",
        "per_mode_detailed": "PerGame",
        "timeout": 60,
    }
    if last_n_games is not None:
        kwargs["last_n_games"] = int(last_n_games)

    df = leaguedashplayerstats.LeagueDashPlayerStats(**kwargs).get_data_frames()[0]
    return _cache_set(cache_key, df)


@mcp.tool()
def get_my_roster_and_league(
    username: str = DEFAULT_USERNAME, league_id: str = DEFAULT_LEAGUE_ID
) -> str:
    """Kullanicinin kadrosunu (starters, bench, IR) ve ligdeki diger takimlari canli olarak getirir."""
    try:
        bundle = _get_league_bundle(username, league_id)
    except Exception as e:
        return f"HATA: Sleeper lig/kadro verisi cekilemedi ({e})."

    user_id = (bundle.get("user") or {}).get("user_id")
    league = bundle.get("league") or {}
    users = bundle.get("users") or []
    rosters = bundle.get("rosters") or []
    players = _get_players()

    user_map = {
        u["user_id"]: u.get("display_name") or u.get("username") for u in users
    }
    lines = [
        f"LIG ADI: {league.get('name')} | SEZON: {league.get('season')} | KULLANICI: {username} ({user_id})",
        "",
    ]

    for r in rosters:
        owner = user_map.get(r.get("owner_id"), "Bilinmiyor")
        is_me = " [BENIM KADROM]" if r.get("owner_id") == user_id else ""
        starters = [_format_player(x, players) for x in (r.get("starters") or [])]
        bench = [
            _format_player(x, players)
            for x in (r.get("players") or [])
            if x not in (r.get("starters") or [])
        ]
        ir = [_format_player(x, players) for x in (r.get("reserve") or [])]
        lines.append(f"=== TAKIM: {owner}{is_me} ===")
        lines.append("Starters: " + (", ".join(starters) if starters else "-"))
        lines.append("Bench: " + (", ".join(bench) if bench else "-"))
        lines.append("IR: " + (", ".join(ir) if ir else "-"))
        lines.append("")

    return "\n".join(lines)


@mcp.tool()
def get_trending_players(lookback_hours: int = 48, limit: int = 25) -> str:
    """Sleeper NBA uzerinde son saatlerde en cok eklenen (trending add) oyunculari getirir."""
    try:
        trending = _get_json(
            f"https://api.sleeper.app/v1/players/nba/trending/add?lookback_hours={lookback_hours}&limit={limit}"
        )
        players = _get_players()
    except Exception as e:
        return f"HATA: Trending oyuncu verisi cekilemedi ({e})."

    lines = [f"=== SON {lookback_hours} SAAT TRENDING ADD (TOP {limit}) ==="]
    for item in trending:
        pid = str(item.get("player_id"))
        cnt = item.get("count")
        lines.append(f"- {_format_player(pid, players)} | Eklenme: {cnt}")
    return "\n".join(lines)


@mcp.tool()
def get_free_agents(
    league_id: str = DEFAULT_LEAGUE_ID,
    position: str = "",
    team: str = "",
    limit: int = 60,
) -> str:
    """Ligdeki tum kadrolarda (rosters + reserve) bulunan oyunculari cikarip kalan Free Agent / Waiver havuzunu dondurur."""
    try:
        bundle = _get_league_bundle(DEFAULT_USERNAME, league_id)
        rosters = bundle.get("rosters") or []
        players = _get_players()
    except Exception as e:
        return f"HATA: Free Agent havuzu olusturulamadi ({e})."

    rostered_ids = set()
    for r in rosters:
        for pid in (r.get("players") or []):
            rostered_ids.add(str(pid))
        for pid in (r.get("reserve") or []):
            rostered_ids.add(str(pid))

    pos_filter = position.strip().upper()
    team_filter = team.strip().upper()

    free_agents = []
    for pid, info in players.items():
        if not isinstance(info, dict):
            continue
        if str(pid) in rostered_ids:
            continue
        if info.get("active") is False:
            continue

        p_team = (info.get("team") or "").strip().upper()
        if not p_team:
            continue

        fpos = [p.upper() for p in (info.get("fantasy_positions") or [])]
        if pos_filter and pos_filter not in fpos:
            continue
        if team_filter and team_filter != p_team:
            continue

        full = (
            info.get("full_name")
            or f"{info.get('first_name', '')} {info.get('last_name', '')}".strip()
        )
        if not full:
            continue

        status = info.get("injury_status") or "Healthy"
        rank = (
            info.get("search_rank")
            if isinstance(info.get("search_rank"), int)
            else 999999
        )
        free_agents.append(
            (
                rank,
                f"- {full} | Pos: {'/'.join(fpos) or '-'} | Team: {p_team} | Status: {status}",
            )
        )

    free_agents.sort(key=lambda x: x[0])
    selected = [line for _, line in free_agents[:limit]]

    header = (
        f"=== FREE AGENT HAVUZU (Lig: {league_id} | Kadrodaki Oyuncu: {len(rostered_ids)} | "
        f"Pos: {pos_filter or 'TUMU'} | Team: {team_filter or 'TUMU'}) ==="
    )
    if not selected:
        return f"{header}\nKriterlere uygun Free Agent bulunamadi."
    return header + "\n" + "\n".join(selected)


@mcp.tool()
def get_full_box_score(
    season: str = "2026-27",
    last_n_days: int = 5,
    player_name: str = "",
    team: str = "",
    min_minutes: float = 0.0,
) -> str:
    """PTS, REB, AST, STL, BLK, TOV, FG3M ve MIN iceren detayli oyuncu mac loglarini dondurur."""
    try:
        import pandas as pd
    except ImportError:
        return "HATA: pandas yuklu degil."

    try:
        df = _get_player_game_logs_df(season).copy()
    except Exception as e:
        return f"HATA: NBA box score verisi cekilemedi ({e})."

    if df is None or df.empty:
        return "Secilen sezon icin mac logu bulunamadi."

    df["GAME_DATE_DT"] = pd.to_datetime(df["GAME_DATE"], errors="coerce")
    df = df.dropna(subset=["GAME_DATE_DT"])
    cutoff = df["GAME_DATE_DT"].max() - pd.Timedelta(days=max(1, int(last_n_days)) - 1)
    recent = df[df["GAME_DATE_DT"] >= cutoff].copy()

    recent["MIN_NUM"] = pd.to_numeric(recent["MIN"], errors="coerce").fillna(0.0)
    recent = recent[recent["MIN_NUM"] >= float(min_minutes)]

    if player_name.strip():
        q = player_name.strip().lower()
        recent = recent[
            recent["PLAYER_NAME"].str.lower().str.contains(q, na=False)
        ]

    if team.strip():
        t = team.strip().upper()
        recent = recent[recent["TEAM_ABBREVIATION"].str.upper() == t]

    if recent.empty:
        return "Filtrelere uygun box score kaydi bulunamadi."

    recent = recent.sort_values(
        by=["GAME_DATE_DT", "MIN_NUM"], ascending=[False, False]
    )

    desired_cols = [
        "GAME_DATE",
        "PLAYER_NAME",
        "TEAM_ABBREVIATION",
        "MATCHUP",
        "WL",
        "MIN",
        "PTS",
        "REB",
        "AST",
        "STL",
        "BLK",
        "TOV",
        "FG3M",
    ]
    existing_cols = [c for c in desired_cols if c in recent.columns]
    return recent[existing_cols].head(150).to_csv(index=False)


@mcp.tool()
def get_sleeper_season_totals(
    season: str = "2026",
    player_name: str = "",
    limit: int = 30,
    only_players: bool = True,
) -> str:
    """Sleeper stats uc noktasindan tf ve ff dahil ham verileri cekip ozel lig FP puanini ve pozisyon bazli FP/G siralamalarini hesaplar."""
    cache_key = f"sleeper_stats:{season}"
    try:
        data = _cache_get(cache_key, _NBA_TTL_SECONDS)
        if data is None:
            url = f"https://api.sleeper.com/stats/nba/{season}?season_type=regular"
            data = _cache_set(cache_key, _get_json(url))
        players = _get_players()
    except Exception as e:
        return f"HATA: Sleeper sezon istatistikleri cekilemedi ({e})."

    if not isinstance(data, list):
        return f"Beklenmeyen yanit formati: {type(data)}"

    valid_pos = {"PG", "SG", "SF", "PF", "C"}
    parsed_items = []
    pos_buckets: dict[str, list[dict]] = {}

    for entry in data:
        if not isinstance(entry, dict):
            continue
        st = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
        if not st:
            continue

        pid = str(entry.get("player_id") or "")
        p_obj = entry.get("player") if isinstance(entry.get("player"), dict) else {}
        p_cache = players.get(pid) if isinstance(players.get(pid), dict) else {}

        full_name = (
            p_cache.get("full_name")
            or f"{p_obj.get('first_name', '')} {p_obj.get('last_name', '')}".strip()
            or pid
        )
        team = str(entry.get("team") or p_cache.get("team") or "-")
        raw_fpos = p_cache.get("fantasy_positions") or p_obj.get("fantasy_positions") or []
        pos_list = [str(x).strip().upper() for x in raw_fpos if str(x).strip()]
        is_team_row = ("TEAM" in pos_list) or (len(pid) <= 3 and pid.isalpha())
        pos_str = "/".join(pos_list) if pos_list else ("TEAM" if is_team_row else "-")

        if only_players and is_team_row:
            continue

        gp = float(st.get("gp") or 0.0)
        fp_total = _calc_custom_sleeper_fp(st)
        fp_pg = round(fp_total / gp, 2) if gp > 0 else 0.0

        item = {
            "pid": pid,
            "full_name": full_name,
            "team": team,
            "pos_list": pos_list,
            "pos_str": pos_str,
            "is_team_row": is_team_row,
            "gp": gp,
            "fp_total": fp_total,
            "fp_pg": fp_pg,
            "st": st,
        }
        parsed_items.append(item)

        if gp > 0 and not is_team_row:
            for p_code in pos_list:
                if p_code in valid_pos:
                    pos_buckets.setdefault(p_code, []).append(item)

    per_pid_ranks: dict[str, list[str]] = {}
    for p_code, p_rows in pos_buckets.items():
        sorted_by_fpg = sorted(p_rows, key=lambda x: x["fp_pg"], reverse=True)
        for idx, it in enumerate(sorted_by_fpg, start=1):
            per_pid_ranks.setdefault(it["pid"], []).append(f"{p_code} #{idx}")

    q = player_name.strip().lower()
    rows = []

    for it in parsed_items:
        if q and q not in it["full_name"].lower():
            continue

        st = it["st"]
        gp = it["gp"]
        fp_total = it["fp_total"]
        fp_pg = it["fp_pg"]
        rank_str = " ? ".join(per_pid_ranks.get(it["pid"], [])) or ("-" if it["is_team_row"] else "Unranked")

        rows.append((
            fp_total,
            f"- {it['full_name']} ({it['pos_str']}, {it['team']}) | Poz. Sira: {rank_str} | "
            f"GP: {int(gp)} | Toplam FP: {fp_total} | Mac Basi FP: {fp_pg} | "
            f"PTS:{st.get('pts',0)} REB:{st.get('reb',0)} AST:{st.get('ast',0)} "
            f"STL:{st.get('stl',0)} BLK:{st.get('blk',0)} TO:{st.get('to',0)} TPM:{st.get('tpm',0)} "
            f"DD:{st.get('dd',0)} TD:{st.get('td',0)} 40+:{st.get('bonus_pt_40p',0)} "
            f"50+:{st.get('bonus_pt_50p',0)} TF:{st.get('tf',0)} FF:{st.get('ff',0)}",
        ))

    rows.sort(key=lambda x: x[0], reverse=True)
    selected = [line for _, line in rows[: int(limit)]]
    if not selected:
        return f"'{player_name}' icin istatistik kaydi bulunamadi."

    return (
        f"=== SLEEPER OZEL FP OZETI (Sezon: {season} | TF & FF Dahil) ===\n"
        + "\n".join(selected)
    )


@mcp.tool()
def get_role_usage_trends(
    season: str = "2026-27",
    recent_games: int = 3,
    min_season_minutes: float = 12.0,
    limit: int = 25,
    include_players: str = "",
) -> str:
    """NBA Stats Advanced verisinden resmi USG_PCT ve MIN degisimlerini cekerek rolu buyuyen oyunculari ve istenen kadro oyuncularini listeler."""
    try:
        import pandas as pd
    except ImportError:
        return "HATA: pandas yuklu degil."

    n_rec = max(1, int(recent_games))

    try:
        seas_stats = _get_dash_advanced_df(season, last_n_games=None).copy()
        rec_stats = _get_dash_advanced_df(season, last_n_games=n_rec).copy()
    except Exception as e:
        return f"HATA: NBA Advanced istatistik verisi cekilemedi ({e})."

    if seas_stats is None or seas_stats.empty:
        return "Secilen sezon icin Advanced istatistik verisi bulunamadi."
    if rec_stats is None or rec_stats.empty:
        return f"Son {n_rec} mac icin Advanced istatistik verisi bulunamadi."

    seas_stats["PLAYER_ID"] = seas_stats["PLAYER_ID"].astype(str)
    rec_stats["PLAYER_ID"] = rec_stats["PLAYER_ID"].astype(str)

    seas_stats["MIN_NUM"] = pd.to_numeric(seas_stats["MIN"], errors="coerce").fillna(0.0)
    rec_stats["MIN_NUM"] = pd.to_numeric(rec_stats["MIN"], errors="coerce").fillna(0.0)

    if "USG_PCT" not in seas_stats.columns or "USG_PCT" not in rec_stats.columns:
        return "HATA: NBA Stats Advanced yanitinda USG_PCT sutunu bulunamadi."

    seas_stats["USG_NUM"] = pd.to_numeric(seas_stats["USG_PCT"], errors="coerce").fillna(0.0)
    rec_stats["USG_NUM"] = pd.to_numeric(rec_stats["USG_PCT"], errors="coerce").fillna(0.0)

    if 0 < seas_stats["USG_NUM"].max() <= 1.0:
        seas_stats["USG_NUM"] = seas_stats["USG_NUM"] * 100.0
    if 0 < rec_stats["USG_NUM"].max() <= 1.0:
        rec_stats["USG_NUM"] = rec_stats["USG_NUM"] * 100.0

    merged = pd.merge(
        seas_stats[["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "GP", "MIN_NUM", "USG_NUM"]],
        rec_stats[["PLAYER_ID", "GP", "MIN_NUM", "USG_NUM"]],
        on="PLAYER_ID",
        suffixes=("_SEAS", "_REC"),
        how="inner",
    )

    if merged.empty:
        return "Sezon ve son mac kayitlari birlestirilemedi."

    rec_fp_map = {}
    try:
        gl_df = _get_player_game_logs_df(season).copy()
        if gl_df is not None and not gl_df.empty:
            gl_df["PLAYER_ID"] = gl_df["PLAYER_ID"].astype(str)
            gl_df["GAME_DATE_DT"] = pd.to_datetime(gl_df["GAME_DATE"], errors="coerce")
            gl_df = gl_df.dropna(subset=["GAME_DATE_DT"]).sort_values(
                ["PLAYER_ID", "GAME_DATE_DT"], ascending=[True, False]
            )
            for pid, grp in gl_df.groupby("PLAYER_ID"):
                top_g = grp.head(n_rec)
                if top_g.empty:
                    continue
                fp_sum = 0.0
                for _, r in top_g.iterrows():
                    fp_sum += _calc_custom_sleeper_fp({
                        "pts": r.get("PTS", 0),
                        "reb": r.get("REB", 0),
                        "ast": r.get("AST", 0),
                        "stl": r.get("STL", 0),
                        "blk": r.get("BLK", 0),
                        "tov": r.get("TOV", 0),
                        "fg3m": r.get("FG3M", 0),
                    })
                rec_fp_map[pid] = round(fp_sum / len(top_g), 2)
    except Exception:
        rec_fp_map = {}

    merged["DELTA_MIN"] = merged["MIN_NUM_REC"] - merged["MIN_NUM_SEAS"]
    merged["DELTA_USG"] = merged["USG_NUM_REC"] - merged["USG_NUM_SEAS"]
    merged["ROLE_SCORE"] = (merged["DELTA_MIN"] * 1.2) + (merged["DELTA_USG"] * 1.0)

    requested_terms = [
        t.strip().lower() for t in include_players.split(",") if t.strip()
    ]

    pinned_df = pd.DataFrame()
    unmatched_terms = []
    if requested_terms:
        mask = merged["PLAYER_NAME"].str.lower().apply(
            lambda name: any(term in name for term in requested_terms)
        )
        pinned_df = merged[mask].copy()
        for term in requested_terms:
            found = merged["PLAYER_NAME"].str.lower().str.contains(term, regex=False, na=False).any()
            if not found:
                unmatched_terms.append(term)

    general_df = merged[merged["MIN_NUM_SEAS"] >= float(min_season_minutes)].copy()
    if not pinned_df.empty:
        general_df = general_df[~general_df["PLAYER_ID"].isin(pinned_df["PLAYER_ID"])]
    general_df = general_df.sort_values(by="ROLE_SCORE", ascending=False).head(int(limit))

    def _fmt_row(row) -> str:
        pid = str(row["PLAYER_ID"])
        fp_str = f" | Son {int(row['GP_REC'])}m Yak. FP/G: {rec_fp_map[pid]}" if pid in rec_fp_map else ""
        return (
            f"- {row['PLAYER_NAME']} ({row['TEAM_ABBREVIATION']}) | "
            f"MIN: {row['MIN_NUM_SEAS']:.1f} -> {row['MIN_NUM_REC']:.1f} ({row['DELTA_MIN']:+.1f}) | "
            f"USG%: {row['USG_NUM_SEAS']:.1f}% -> {row['USG_NUM_REC']:.1f}% ({row['DELTA_USG']:+.1f}%) | "
            f"Sez GP:{int(row['GP_SEAS'])} | Son {int(row['GP_REC'])}m{fp_str}"
        )

    lines = [
        f"=== RESMI USG% & DAKIKA TRENDI (Son {n_rec} Mac vs Sezon Ort. | Genel Min >= {min_season_minutes} dk) ==="
    ]

    if not pinned_df.empty:
        lines.append("--- ISTENEN OYUNCULAR (Limit & Min Dakika Filtresi Disi Dahil) ---")
        for _, row in pinned_df.sort_values(by="ROLE_SCORE", ascending=False).iterrows():
            lines.append(_fmt_row(row))

    if unmatched_terms:
        lines.append(
            "--- ESLESMEYEN / KAYDI OLMAYAN ISIMLER: "
            + ", ".join(unmatched_terms)
            + " (Son N macta DNP/sakatlik veya isim/sezon filtresi nedeniyle donmemis olabilir) ---"
        )

    lines.append(f"--- GENEL ROL IVMESI (TOP {int(limit)}) ---")
    for _, row in general_df.iterrows():
        lines.append(_fmt_row(row))

    return "\n".join(lines)


@mcp.tool()
def get_remaining_games_this_week(
    teams: str = "",
    as_of_date: str = "",
) -> str:
    """Icinde bulunulan haftanin Pazar gunune kadar (dahil) takimlarin kalan mac sayisini ve fiksturunu hesaplar."""
    import urllib.request
    from datetime import datetime, timedelta

    if as_of_date.strip():
        try:
            start_dt = datetime.strptime(as_of_date.strip(), "%Y-%m-%d").date()
        except ValueError:
            return "HATA: as_of_date formati YYYY-MM-DD olmalidir (ornegin 2026-11-27)."
    else:
        start_dt = datetime.now().date()

    days_to_sunday = 6 - start_dt.weekday()
    end_dt = start_dt + timedelta(days=days_to_sunday)

    if isinstance(teams, list):
        team_list = [str(t).strip().upper() for t in teams if str(t).strip()]
    else:
        team_list = [t.strip().upper() for t in str(teams).split(",") if t.strip()]

    team_games: dict[str, list[tuple[str, str]]] = {}
    loaded = False

    # 1. Birincil kaynak: NBA resmi scheduleLeagueV2.json (tam NBA/Referer basliklariyla)
    try:
        sched_data = _cache_get("nba_full_schedule_v2", _SCHEDULE_TTL_SECONDS)
        if sched_data is None:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Referer": "https://www.nba.com/",
                "Origin": "https://www.nba.com",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
            }
            req = urllib.request.Request(
                "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json",
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                sched_data = json.loads(resp.read().decode("utf-8"))
            _cache_set("nba_full_schedule_v2", sched_data)

        game_dates = sched_data.get("leagueSchedule", {}).get("gameDates", [])
        if game_dates:
            for gd in game_dates:
                for g in gd.get("games", []):
                    raw_date = str(g.get("gameDateEst") or gd.get("gameDate") or "")
                    g_date = None
                    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
                        try:
                            g_date = datetime.strptime(raw_date[:10], fmt).date()
                            break
                        except ValueError:
                            continue
                    if g_date is None or not (start_dt <= g_date <= end_dt):
                        continue

                    home = str(g.get("homeTeam", {}).get("teamTricode", "")).upper()
                    away = str(g.get("awayTeam", {}).get("teamTricode", "")).upper()
                    if not home or not away:
                        continue

                    d_str = g_date.strftime("%Y-%m-%d")
                    team_games.setdefault(home, []).append((d_str, f"vs {away}"))
                    team_games.setdefault(away, []).append((d_str, f"@ {home}"))
            loaded = True
    except Exception:
        loaded = False

    # 2. Yedek kaynak: Tarih araligindaki her gun icin ESPN NBA Scoreboard API
    if not loaded:
        try:
            cur = start_dt
            while cur <= end_dt:
                ymd = cur.strftime("%Y%m%d")
                d_str = cur.strftime("%Y-%m-%d")
                cache_k = f"espn_nba_sb:{ymd}"
                sb = _cache_get(cache_k, 3600)
                if sb is None:
                    sb = _get_json(
                        f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={ymd}",
                        timeout=15,
                    )
                    _cache_set(cache_k, sb)

                for ev in sb.get("events", []):
                    comps = ev.get("competitions", [])
                    if not comps:
                        continue
                    competitors = comps[0].get("competitors", [])
                    home = ""
                    away = ""
                    for c in competitors:
                        abbr = str(c.get("team", {}).get("abbreviation", "")).upper()
                        abbr_map = {"GS": "GSW", "NY": "NYK", "NO": "NOP", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
                        abbr = abbr_map.get(abbr, abbr)
                        if c.get("homeAway") == "home":
                            home = abbr
                        elif c.get("homeAway") == "away":
                            away = abbr
                    if home and away:
                        team_games.setdefault(home, []).append((d_str, f"vs {away}"))
                        team_games.setdefault(away, []).append((d_str, f"@ {home}"))
                cur += timedelta(days=1)
            loaded = True
        except Exception as e:
            return f"HATA: NBA fikstur/mac verisi cekilemedi ({e})."

    target_teams = sorted(set(team_list)) if team_list else sorted(team_games.keys())
    lines = [
        f"=== HAFTALIK KALAN MACLAR ({start_dt} -> {end_dt} Pazar) ==="
    ]
    for tm in target_teams:
        games = sorted(team_games.get(tm, []), key=lambda x: x[0])
        match_str = ", ".join(f"{d} ({m})" for d, m in games) if games else "-"
        lines.append(f"- {tm}: {len(games)} mac | {match_str}")

    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
