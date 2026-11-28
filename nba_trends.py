"""cdn.nba.com box score'larindan rol/ivme (MIN, USG%, yakin FP) hesaplar.

Neden: stats.nba.com GitHub Actions gibi bulut IP'lerinden sik engelleniyor veya zaman asimina
ugruyor. cdn.nba.com (fikstur icin zaten kullandigimiz kaynak) bu sorunu yasamiyor.

ONEMLI - USG% resmi degerdir DEGIL:
  NBA'in resmi tanimi (FGA + Possession Ending FTA + TO) / POSS olup olay bazli (play-by-play)
  veri gerektirir. Burada Basketball-Reference'in box score formulu kullanilir:
      USG% = 100 * (FGA + 0.44*FTA + TOV) * (TmMP/5) / (MP * (TmFGA + 0.44*TmFTA + TmTOV))
  Sezon ve son N mac icin toplamlar uzerinden hesaplanir; takim toplamlari yalnizca oyuncunun
  oynadigi maclarla sinirlidir ("sahadayken" mantigina yaklasmak icin).

Biten maclar degismedigi icin her mac bir kez indirilir ve box_cache.json'a kompakt yazilir.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Callable

SCHEDULE_URL = "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json"
BOX_URL = "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{gid}.json"
FT_POSSESSION_WEIGHT = 0.44  # Basketball-Reference USG% katsayisi (resmi NBA degeri degil)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _http_json(url: str, timeout: int = 20, retries: int = 2):
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - ag/JSON hatalarinin hepsi ayni sekilde ele alinir
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def parse_minutes(val) -> float:
    """'PT34M12.00S', '34:12' veya sayi -> dakika (float)."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return 0.0
    m = re.fullmatch(r"PT(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", s)
    if m:
        return int(m.group(1) or 0) + float(m.group(2) or 0.0) / 60.0
    m = re.fullmatch(r"(\d+):(\d{1,2})", s)
    if m:
        return int(m.group(1)) + int(m.group(2)) / 60.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _to_iso_date(raw: str) -> str:
    raw = (raw or "")[:10]
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def list_final_games(sched: dict) -> list[dict]:
    """Fiksturden bitmis (gameStatus=3) ve normal sezon (gameId 002...) maclarini dondurur."""
    out: list[dict] = []
    for gd in (sched.get("leagueSchedule") or {}).get("gameDates", []) or []:
        for g in gd.get("games", []) or []:
            gid = str(g.get("gameId") or "")
            if not gid.startswith("002"):
                continue
            try:
                status = int(g.get("gameStatus") or 0)
            except (TypeError, ValueError):
                status = 0
            if status != 3:
                continue
            date = _to_iso_date(str(g.get("gameDateEst") or gd.get("gameDate") or ""))
            if not date:
                continue
            out.append({"gid": gid, "date": date})
    return out


def _num(d: dict, key: str) -> float:
    try:
        return float(d.get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def parse_box(js: dict, gid: str, date: str) -> dict | None:
    """liveData boxscore JSON'unu kompakt kayda cevirir. Oyuncu verisi yoksa None doner."""
    game = js.get("game") or js
    teams: dict[str, dict] = {}
    players: list[dict] = []

    for side in ("homeTeam", "awayTeam"):
        t = game.get(side) or {}
        tri = str(t.get("teamTricode") or "").upper()
        if not tri:
            continue
        t_min = t_fga = t_fta = t_tov = 0.0
        for p in t.get("players", []) or []:
            st = p.get("statistics") or {}
            mins = parse_minutes(st.get("minutes"))
            if mins <= 0:
                continue  # DNP / inactive
            name = (p.get("name") or f"{p.get('firstName', '')} {p.get('familyName', '')}").strip()
            if not name:
                continue
            rec = {
                "pid": str(p.get("personId") or name),
                "name": name,
                "team": tri,
                "min": round(mins, 3),
                "pts": _num(st, "points"),
                "reb": _num(st, "reboundsTotal"),
                "ast": _num(st, "assists"),
                "stl": _num(st, "steals"),
                "blk": _num(st, "blocks"),
                "tov": _num(st, "turnovers"),
                "fg3m": _num(st, "threePointersMade"),
                "fga": _num(st, "fieldGoalsAttempted"),
                "fta": _num(st, "freeThrowsAttempted"),
            }
            players.append(rec)
            t_min += mins
            t_fga += rec["fga"]
            t_fta += rec["fta"]
            t_tov += rec["tov"]

        # Takim top kaybi (takim TO'lari dahil) varsa onu kullan
        t_stats = t.get("statistics") or {}
        team_tov = _num(t_stats, "turnoversTotal")
        teams[tri] = {
            "min": round(t_min, 3),
            "fga": t_fga,
            "fta": t_fta,
            "tov": max(t_tov, team_tov),
        }

    if not players:
        return None
    return {"gid": gid, "date": date, "teams": teams, "players": players}


def _load_cache(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return dict(raw.get("games") or {})
    except (OSError, ValueError):
        return {}


def _save_cache(path: Path, games: dict) -> None:
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"games": games}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        print(f"UYARI: box score cache yazilamadi: {exc}")


def _fetch_game(g: dict) -> dict | None:
    js = _http_json(BOX_URL.format(gid=g["gid"]), timeout=15, retries=2)
    return parse_box(js, g["gid"], g["date"])


def default_fp(st: dict) -> float:
    """Lig puanlamasi (dis fonksiyon verilmezse yedek)."""
    return round(
        st.get("pts", 0) * 0.5 + st.get("reb", 0) + st.get("ast", 0)
        + st.get("stl", 0) * 2 + st.get("blk", 0) * 2 - st.get("tov", 0)
        + st.get("fg3m", 0) * 0.5 + st.get("dd", 0) + st.get("td", 0) * 2
        + st.get("bonus_pt_40p", 0) * 2 + st.get("bonus_pt_50p", 0) * 2,
        2,
    )


def _game_fp(p: dict, fp_fn: Callable[[dict], float]) -> float:
    cats = sum(1 for k in ("pts", "reb", "ast", "stl", "blk") if p[k] >= 10)
    st = dict(p)
    st["dd"] = 1.0 if cats >= 2 else 0.0
    st["td"] = 1.0 if cats >= 3 else 0.0
    st["bonus_pt_40p"] = 1.0 if p["pts"] >= 40 else 0.0
    st["bonus_pt_50p"] = 1.0 if p["pts"] >= 50 else 0.0
    return float(fp_fn(st))  # tf/ff (teknik/flagrant) box score'da yok, hesaba katilmaz


def _aggregate(entries: list[tuple]) -> tuple[float, float]:
    """(ort. dakika, USG%) dondurur. entries: (date, gid, oyuncu, takim_kaydi)."""
    w = FT_POSSESSION_WEIGHT
    mp = sum(e[2]["min"] for e in entries)
    num = sum(e[2]["fga"] + w * e[2]["fta"] + e[2]["tov"] for e in entries)
    tm_mp5 = sum(e[3]["min"] / 5.0 for e in entries)
    tm_num = sum(e[3]["fga"] + w * e[3]["fta"] + e[3]["tov"] for e in entries)
    usg = 100.0 * num * tm_mp5 / (mp * tm_num) if mp > 0 and tm_num > 0 else 0.0
    return mp / len(entries), usg


def compute_trends(
    games: dict,
    valid_gids: set[str],
    recent_games: int,
    include_keys: set[str] | None,
    norm_fn: Callable[[str], str],
    fp_fn: Callable[[dict], float],
) -> dict[str, dict]:
    by_pid: dict[str, list[tuple]] = {}
    for gid, rec in games.items():
        if gid not in valid_gids:
            continue
        for p in rec["players"]:
            tm = rec["teams"].get(p["team"])
            if tm:
                by_pid.setdefault(p["pid"], []).append((rec["date"], gid, p, tm))

    out: dict[str, dict] = {}
    n_rec = max(1, int(recent_games))
    for entries in by_pid.values():
        entries.sort(key=lambda e: (e[0], e[1]), reverse=True)  # yeniden eskiye
        latest = entries[0][2]
        key = norm_fn(latest["name"])
        if include_keys is not None and key not in include_keys:
            continue
        if key in out and out[key]["gp"] >= len(entries):
            continue

        recent = entries[:n_rec]
        min_s, usg_s = _aggregate(entries)
        min_r, usg_r = _aggregate(recent)
        rec_fp = sum(_game_fp(e[2], fp_fn) for e in recent) / len(recent)
        out[key] = {
            "name": latest["name"],
            "team": latest["team"],
            "min_seas": round(min_s, 1),
            "min_rec3": round(min_r, 1),
            "d_min": round(min_r - min_s, 1),
            "usg_seas": round(usg_s, 1),
            "usg_rec3": round(usg_r, 1),
            "d_usg": round(usg_r - usg_s, 1),
            "rec_fp": round(rec_fp, 2),
            "gp": len(entries),
            "gp_rec": len(recent),
        }
    return out


def build_trend_records(
    cache_path: Path,
    recent_games: int,
    include_keys: set[str] | None,
    norm_fn: Callable[[str], str],
    fp_fn: Callable[[dict], float] | None = None,
    workers: int = 8,
    max_fail_ratio: float = 0.5,
    log: Callable[[str], None] = print,
) -> tuple[dict[str, dict], dict]:
    """Fiksturu cek, eksik box score'lari indir, trendleri hesapla. (kayitlar, bilgi) doner."""
    fp_fn = fp_fn or default_fp
    games = _load_cache(cache_path)
    info = {"final_games": 0, "fetched": 0, "failed": 0, "schedule_ok": True}

    try:
        final = list_final_games(_http_json(SCHEDULE_URL, timeout=20, retries=2))
    except Exception as exc:  # noqa: BLE001
        log(f"UYARI: Fikstur alinamadi ({exc}); yalnizca cache'teki maclar kullanilacak.")
        final = [{"gid": gid, "date": rec["date"]} for gid, rec in games.items()]
        info["schedule_ok"] = False
    info["final_games"] = len(final)

    missing = [g for g in final if g["gid"] not in games]
    if missing and info["schedule_ok"]:
        log(f"{len(missing)} yeni box score indiriliyor (cdn.nba.com)...")
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = {ex.submit(_fetch_game, g): g for g in missing}
            for fut in as_completed(futs):
                try:
                    rec = fut.result()
                except Exception as exc:  # noqa: BLE001
                    info["failed"] += 1
                    if info["failed"] <= 3:
                        log(f"UYARI: box score alinamadi ({futs[fut]['gid']}): {exc}")
                    continue
                if rec is None:
                    info["failed"] += 1
                    continue
                games[rec["gid"]] = rec
                info["fetched"] += 1
        if info["fetched"]:
            _save_cache(cache_path, games)
        if info["failed"] > max_fail_ratio * len(missing):
            log(f"UYARI: {len(missing)} mactan {info['failed']} tanesi alinamadi; trend eksik olabilir.")

    valid = {g["gid"] for g in final}
    records = compute_trends(games, valid, recent_games, include_keys, norm_fn, fp_fn)
    return records, info
