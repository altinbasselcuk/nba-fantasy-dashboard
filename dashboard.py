from __future__ import annotations

import html
import json
import re
import argparse
import unicodedata
import webbrowser
from datetime import datetime
from pathlib import Path

import nba_trends
import sleeper_mcp


def _call_tool(tool_obj, *args, **kwargs):
    fn = getattr(tool_obj, "fn", tool_obj)
    return fn(*args, **kwargs)

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def _norm_name(name: str) -> str:
    """Aksan, noktalama ve Jr/Sr/III gibi ekleri atarak eslestirme anahtari uretir."""
    txt = unicodedata.normalize("NFKD", name or "")
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    txt = re.sub(r"[^a-z0-9\s]", " ", txt.lower())
    tokens = [t for t in txt.split() if t]
    while len(tokens) > 1 and tokens[-1] in _NAME_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _is_valid_player_name(name: str) -> bool:
    """Bos, tireden veya yalnizca rakamlardan olusan hayalet kayitlari eler (orn. '0')."""
    clean = (name or "").strip()
    return bool(clean) and re.search(r"[A-Za-z\u00C0-\u024F]", clean) is not None


def _json_for_script(obj) -> str:
    """JSON'u <script> icine guvenle gomer."""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def _parse_all_teams_roster_text(roster_text: str) -> tuple[list[dict], list[str], str]:
    """get_my_roster_and_league metninden ligdeki tum takimlarin oyuncularini ayiklar."""
    teams_order: list[str] = []
    all_teams: dict[str, list[dict]] = {}
    current_owner = ""

    line_re = re.compile(
        r"^(?P<name>.+?)\s+\((?P<pos>[^,)]+),\s*(?P<team>[^)]+)\)(?:\s+\[INJ:\s*(?P<inj>[^\]]+)\])?$"
    )

    for raw_line in roster_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("=== TAKIM:"):
            header_body = line.replace("=== TAKIM:", "").replace("===", "").strip()
            # [BENIM KADROM] gibi tum koseli parantez etiketlerini temizle
            clean_header = re.sub(r"\s*\[[^\]]*\]\s*", " ", header_body).strip() or "Bilinmiyor"

            current_owner = clean_header
            if current_owner not in all_teams:
                all_teams[current_owner] = []
                teams_order.append(current_owner)
            continue

        slot = None
        lower_line = line.lower()
        if lower_line.startswith("starters:"):
            slot = "STARTER"
            payload = line.split(":", 1)[1].strip()
        elif lower_line.startswith("bench:"):
            slot = "BENCH"
            payload = line.split(":", 1)[1].strip()
        elif lower_line.startswith("ir:") or lower_line.startswith("taxi:"):
            slot = "IR"
            payload = line.split(":", 1)[1].strip()
        else:
            continue

        if not payload or payload == "-":
            continue

        parts = [x.strip() for x in re.split(r",\s*(?![^()]*\))", payload) if x.strip()]
        for chunk in parts:
            m = line_re.match(chunk)
            if m and not _is_valid_player_name(m.group("name")):
                continue
            if m:
                item = {
                    "name": m.group("name").strip(),
                    "pos": m.group("pos").strip(),
                    "team": m.group("team").strip().upper(),
                    "inj": (m.group("inj") or "Healthy").strip(),
                    "slot": slot,
                    "owner": current_owner,
                }
            else:
                clean_name = re.sub(r"\[[^\]]*\]", "", chunk).strip()
                if not _is_valid_player_name(clean_name):
                    continue
                item = {
                    "name": clean_name,
                    "pos": "-",
                    "team": "FA",
                    "inj": "Healthy",
                    "slot": slot,
                    "owner": current_owner,
                }

            all_teams.setdefault(current_owner or "Bilinmiyor", []).append(item)

    slot_priority = {"STARTER": 0, "IR": 1, "BENCH": 2, "FA": 3}
    merged_players: list[dict] = []

    for owner in teams_order:
        raw_plist = all_teams.get(owner, [])
        unique_team_players: dict[str, dict] = {}
        for item in raw_plist:
            key = _norm_name(item["name"])
            if not key:
                continue
            existing = unique_team_players.get(key)
            if existing is None:
                rec = dict(item)
                rec["owner"] = owner
                unique_team_players[key] = rec
            else:
                cur_prio = slot_priority.get((item.get("slot") or "FA").upper(), 9)
                old_prio = slot_priority.get((existing.get("slot") or "FA").upper(), 9)
                if cur_prio < old_prio:
                    existing["slot"] = item.get("slot")
                if (not existing.get("inj") or existing.get("inj").lower() == "healthy") and item.get("inj"):
                    existing["inj"] = item["inj"]
        merged_players.extend(unique_team_players.values())

    if merged_players:
        status = f"Ligde {len(teams_order)} takım · {len(merged_players)} oyuncu"
        return merged_players, teams_order, status

    return [], [], "Hiçbir takımda oyuncu bulunamadı"


def _parse_season_totals_text(stats_text: str) -> dict[str, dict]:
    """get_sleeper_season_totals ciktisindan oyuncu bazli sezon toplam ve ortalamalarini cikarir."""
    out: dict[str, dict] = {}
    pat = re.compile(
        r"^-\s+(?P<name>.+?)\s+\((?P<pos>[^,)]+),\s*(?P<team>[^)]+)\)\s+\|\s+"
        r"(?:Poz\.\s*Sira:\s*(?P<pos_rank>[^|]+)\|\s+)?"
        r"GP:\s*(?P<gp>\d+)\s+\|\s+Toplam FP:\s*(?P<tot_fp>-?\d+(?:\.\d+)?)\s+\|\s+Mac Basi FP:\s*(?P<fp_pg>-?\d+(?:\.\d+)?)\s+\|\s+"
        r"PTS:(?P<pts>-?\d+(?:\.\d+)?)\s+REB:(?P<reb>-?\d+(?:\.\d+)?)\s+AST:(?P<ast>-?\d+(?:\.\d+)?)\s+"
        r"STL:(?P<stl>-?\d+(?:\.\d+)?)\s+BLK:(?P<blk>-?\d+(?:\.\d+)?)\s+TO:(?P<to>-?\d+(?:\.\d+)?)\s+TPM:(?P<tpm>-?\d+(?:\.\d+)?)"
    )

    for raw_line in stats_text.splitlines():
        line = raw_line.strip()
        m = pat.match(line)
        if not m:
            continue
        gp = max(1, int(m.group("gp")))
        tot_pts = float(m.group("pts"))
        tot_reb = float(m.group("reb"))
        tot_ast = float(m.group("ast"))
        tot_stl = float(m.group("stl"))
        tot_blk = float(m.group("blk"))
        tot_to = float(m.group("to"))
        tot_tpm = float(m.group("tpm"))

        rec = {
            "name": m.group("name").strip(),
            "pos": m.group("pos").strip(),
            "team": m.group("team").strip().upper(),
            "pos_rank_raw": (m.group("pos_rank") or "").strip(),
            "gp": gp,
            "tot_fp": float(m.group("tot_fp")),
            "fp_pg": float(m.group("fp_pg")),
            "pts_pg": round(tot_pts / gp, 1),
            "reb_pg": round(tot_reb / gp, 1),
            "ast_pg": round(tot_ast / gp, 1),
            "stl_pg": round(tot_stl / gp, 1),
            "blk_pg": round(tot_blk / gp, 1),
            "tov_pg": round(tot_to / gp, 1),
            "tpm_pg": round(tot_tpm / gp, 1),
        }
        out[_norm_name(rec["name"])] = rec

    return out


def _role_badge(d_min: float, d_usg: float) -> str:
    score = (d_min * 1.2) + d_usg
    if score >= 2.5 or (d_min >= 1.5 and d_usg >= 1.0):
        return "🟢"
    if score <= -2.5 or (d_min <= -1.5 and d_usg <= -1.0):
        return "🔴"
    return "🟡"


def _parse_role_trends_text(trends_text: str) -> dict[str, dict]:
    """get_role_usage_trends ciktisindan MIN ve USG% trendlerini cikarir."""
    out: dict[str, dict] = {}
    pat = re.compile(
        r"^-\s+(?P<name>.+?)\s+\((?P<team>[^)]+)\)\s+\|\s+"
        r"MIN:\s*(?P<min_s>-?\d+(?:\.\d+)?)\s*->\s*(?P<min_r>-?\d+(?:\.\d+)?)\s+\((?P<d_min>[+-]?\d+(?:\.\d+)?)\)\s+\|\s+"
        r"USG%:\s*(?P<usg_s>-?\d+(?:\.\d+)?)%\s*->\s*(?P<usg_r>-?\d+(?:\.\d+)?)%\s+\((?P<d_usg>[+-]?\d+(?:\.\d+)?)\%\)"
        r"(?:.*?Yak\.\s*FP/G:\s*(?P<rec_fp>-?\d+(?:\.\d+)?))?"
    )

    for raw_line in trends_text.splitlines():
        line = raw_line.strip()
        m = pat.match(line)
        if not m:
            continue
        d_min = float(m.group("d_min"))
        d_usg = float(m.group("d_usg"))
        badge = _role_badge(d_min, d_usg)

        rec = {
            "name": m.group("name").strip(),
            "team": m.group("team").strip().upper(),
            "min_seas": float(m.group("min_s")),
            "min_rec3": float(m.group("min_r")),
            "d_min": d_min,
            "usg_seas": float(m.group("usg_s")),
            "usg_rec3": float(m.group("usg_r")),
            "d_usg": d_usg,
            "rec_fp": float(m.group("rec_fp")) if m.group("rec_fp") else None,
            "badge": badge,
        }
        out[_norm_name(rec["name"])] = rec

    return out


def _load_trend_cache(path: Path) -> tuple[dict, str]:
    """Son basarili trend snapshot'ini okur. (veri, kayit_zamani) doner."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return dict(raw.get("data") or {}), str(raw.get("saved_at") or "?")
    except (OSError, ValueError):
        return {}, ""


def _save_trend_cache(path: Path, data: dict, saved_at: str) -> None:
    try:
        path.write_text(json.dumps({"saved_at": saved_at, "data": data}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        print(f"UYARI: Trend cache yazilamadi: {exc}")


def _parse_remaining_games_text(rem_text: str) -> dict[str, dict]:
    """get_remaining_games_this_week ciktisindan takim bazli kalan mac sayisi ve detayini cikarir."""
    out: dict[str, dict] = {}
    pat = re.compile(r"^-\s+(?P<team>[A-Z0-9]+):\s+(?P<cnt>\d+)\s+mac\s+\|\s+(?P<detail>.+)$")
    for raw_line in rem_text.splitlines():
        line = raw_line.strip()
        m = pat.match(line)
        if not m:
            continue
        tm = m.group("team").strip().upper()
        detail = m.group("detail").strip()
        out[tm] = {
            "count": int(m.group("cnt")),
            "detail": "" if detail == "-" else detail,
        }
    return out


def _compute_pos_ranks(all_season_stats: list[dict]) -> dict[str, str]:
    """Oyuncunun sahip oldugu her pozisyondaki FP/G siralamasini hesaplar (orn. PG #4 · SG #7)."""
    buckets: dict[str, list[dict]] = {}
    for row in all_season_stats:
        raw_pos = row.get("pos") or ""
        positions = [x.strip().upper() for x in raw_pos.split("/") if x.strip() and x.strip() != "-"]
        for pos_code in positions:
            buckets.setdefault(pos_code, []).append(row)

    per_player_ranks: dict[str, list[str]] = {}
    for pos_code, rows in buckets.items():
        rows_sorted = sorted(rows, key=lambda x: x["fp_pg"], reverse=True)
        for idx, r in enumerate(rows_sorted, start=1):
            key = _norm_name(r["name"])
            per_player_ranks.setdefault(key, []).append(f"{pos_code} #{idx}")

    return {k: " · ".join(v) for k, v in per_player_ranks.items()}


def _is_out_status(inj_text: str) -> bool:
    low = (inj_text or "").strip().lower()
    return low in {"out", "o"} or "out" in low.split() or low.startswith("out")


def _stat_cell(label: str, value: str, highlight: bool = False) -> str:
    cls = "stat-cell highlight-cell" if highlight else "stat-cell"
    return f'<div class="{cls}"><span>{label}</span><strong>{value}</strong></div>'


def _build_card_html(card: dict) -> str:
    min_rec3 = f"{card['min_rec3']:.1f}" if card["min_rec3"] is not None else "-"
    usg_text = (
        f"{card['usg_seas']:.1f}% → {card['usg_rec3']:.1f}% ({card['d_usg']:+.1f}%)"
        if card["usg_rec3"] is not None and card["usg_seas"] is not None
        else "USG% -"
    )
    pos_raw = html.escape(card["pos"] or "-")
    pos_rank = html.escape(card["pos_rank"] or "-")
    inj = html.escape(card["inj"] or "Healthy")
    rem_cnt = int(card["rem_count"])
    rem_detail = html.escape(card["rem_detail"] or "Bu hafta maç yok")
    rec_fp = f"{card['rec_fp']:.1f}" if card["rec_fp"] is not None else "-"
    owner_idx = int(card.get("owner_idx", 0))
    fp_pg_val = float(card.get("fp_pg") or 0.0)
    player_name = html.escape(card["name"])
    team_name = html.escape(card["team"])
    badge = card["badge"]

    inj_low = inj.strip().lower()
    if inj_low == "healthy":
        inj_cls = "inj-ok"
        status_key = "healthy"
        card_status_cls = ""
    elif _is_out_status(inj):
        inj_cls = "inj-out"
        status_key = "out"
        card_status_cls = " is-out"
    else:
        inj_cls = "inj-warn"
        status_key = "warn"
        card_status_cls = " is-warn"

    slot_badge = html.escape(card.get("slot") or "FA")
    slot_cls = f"slot-{slot_badge.lower()}"

    stats_cells = "".join([
        _stat_cell("GP", str(card["gp"])),
        _stat_cell("FP/G", f"{card['fp_pg']:.1f}", highlight=True),
        _stat_cell("MIN", f"{card['min_seas']:.1f}"),
        _stat_cell("PTS", f"{card['pts_pg']:.1f}"),
        _stat_cell("REB", f"{card['reb_pg']:.1f}"),
        _stat_cell("AST", f"{card['ast_pg']:.1f}"),
        _stat_cell("STL", f"{card['stl_pg']:.1f}"),
        _stat_cell("BLK", f"{card['blk_pg']:.1f}"),
        _stat_cell("TOV", f"{card['tov_pg']:.1f}"),
        _stat_cell("3PM", f"{card['tpm_pg']:.1f}"),
    ])

    return (
        f'<article class="player-card{card_status_cls}" data-owner-idx="{owner_idx}" '
        f'data-slot="{slot_badge}" data-pos="{pos_raw}" data-status="{status_key}" '
        f'data-rem="{rem_cnt}" data-fppg="{fp_pg_val:.2f}">'
        f'<div class="card-top">'
        f'<div class="top-left"><span class="mini-label">SON 3 MAÇ ORT. MIN</span><span class="min-val">{min_rec3}</span></div>'
        f'<div class="top-right"><span class="usg-trend">{html.escape(usg_text)}</span><span class="role-badge" title="Rol Trendi">{badge}</span></div>'
        f'</div>'
        f'<div class="card-body">'
        f'<div class="player-header"><div><h3 class="player-name">{player_name}</h3><div class="pos-team">{pos_raw} · {team_name}</div></div><span class="slot-pill {slot_cls}">{slot_badge}</span></div>'
        f'<div class="meta-grid">'
        f'<div class="meta-item"><span>Poz. FP/G Sırası</span><strong>{pos_rank}</strong></div>'
        f'<div class="meta-item"><span>Durum</span><strong class="{inj_cls}">{inj}</strong></div>'
        f'<div class="meta-item"><span>Kalan Maç</span><strong>{rem_cnt} maç</strong></div>'
        f'<div class="meta-item"><span>Yakın FP/G</span><strong class="accent-val">{rec_fp}</strong></div>'
        f'</div>'
        f'<div class="schedule-line">Fikstür: {rem_detail}</div>'
        f'</div>'
        f'<div class="card-bottom">{stats_cells}</div>'
        f'</article>'
    )


def build_dashboard(
    output_path: str = "dashboard.html",
    as_of_date: str = "",
    username: str = "",
    league_id: str = "",
    trend_source: str = "calculated",
) -> Path:
    username = (username or sleeper_mcp.DEFAULT_USERNAME).strip()
    league_id = str(league_id or sleeper_mcp.DEFAULT_LEAGUE_ID).strip()
    roster_txt = _call_tool(sleeper_mcp.get_my_roster_and_league, username, league_id)
    season_txt = _call_tool(sleeper_mcp.get_sleeper_season_totals, season="2026", limit=500)

    all_roster, owners_order, roster_status = _parse_all_teams_roster_text(roster_txt)
    owner_to_idx = {ow: idx for idx, ow in enumerate(owners_order)}

    all_teams = sorted({p["team"] for p in all_roster if p.get("team") and p["team"] != "FA"})
    rem_txt = _call_tool(
        sleeper_mcp.get_remaining_games_this_week,
        teams=",".join(all_teams),
        as_of_date=as_of_date,
    )

    season_map = _parse_season_totals_text(season_txt)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path = out_path.with_name("trends_cache.json")
    now_stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    roster_keys = {_norm_name(p["name"]) for p in all_roster}

    diag = ""
    if trend_source == "official":
        # Resmi NBA Stats (stats.nba.com); bulut IP'lerinde engellenebilir / zaman asimina ugrayabilir
        include_names = ", ".join(dict.fromkeys(p["name"] for p in all_roster if p.get("name")))
        trends_txt = _call_tool(
            sleeper_mcp.get_role_usage_trends,
            season="2026-27",
            recent_games=3,
            min_season_minutes=12.0,
            limit=max(50, len(all_roster) + 10),
            include_players=include_names,
        )
        live_trends = _parse_role_trends_text(trends_txt)
        source_label = "resmi NBA Stats"
        diag = (trends_txt or "").strip().replace("\n", " ")[:300]
    else:
        # cdn.nba.com box score'larindan hesaplanan trend (USG% = Basketball-Reference yontemi, resmi degil)
        calc, info = nba_trends.build_trend_records(
            cache_path=out_path.with_name("box_cache.json"),
            recent_games=3,
            include_keys=roster_keys,
            norm_fn=_norm_name,
            fp_fn=getattr(sleeper_mcp, "_calc_custom_sleeper_fp", None),
        )
        live_trends = {
            k: {**v, "badge": _role_badge(v["d_min"], v["d_usg"])} for k, v in calc.items()
        }
        source_label = "hesaplanan, USG% BBRef yöntemi"
        diag = (
            f"fikstür={'ok' if info['schedule_ok'] else 'HATA'}, biten maç={info['final_games']}, "
            f"yeni={info['fetched']}, başarısız={info['failed']}"
        )

    live_hit = len(roster_keys & live_trends.keys())
    cached, cached_at = _load_trend_cache(cache_path)

    if live_hit == 0:
        print(f"UYARI: Canli trend verisi ALINAMADI (0/{len(roster_keys)}). Ayrinti: {diag!r}")

    trends_map = dict(live_trends)
    stale_hit = 0
    for key, rec in cached.items():
        if key in roster_keys and key not in trends_map:
            trends_map[key] = rec
            stale_hit += 1

    if live_hit:
        _save_trend_cache(cache_path, {**cached, **live_trends}, now_stamp)

    total_keys = max(1, len(roster_keys))
    if live_hit >= 0.5 * total_keys:
        trend_status = f"Trend: {source_label} ({live_hit}/{total_keys} oyuncu)"
    elif stale_hit:
        trend_status = f"Trend: ESKİ veri ({cached_at}) — canlı {live_hit}/{total_keys}, eski {stale_hit}"
    else:
        trend_status = f"Trend: ALINAMADI — rol/ivme etkisiz ({live_hit}/{total_keys})"
    print(trend_status + (f" | {diag}" if diag else ""))
    roster_status = f"{roster_status} · {trend_status}"
    rem_map = _parse_remaining_games_text(rem_txt)
    pos_ranks = _compute_pos_ranks(list(season_map.values()))

    cards: list[dict] = []
    for p in all_roster:
        key = _norm_name(p["name"])
        s = season_map.get(key, {})
        t = trends_map.get(key, {})
        r = rem_map.get(p["team"], {"count": 0, "detail": ""})

        resolved_rank = s.get("pos_rank_raw") or pos_ranks.get(key, "-")
        ow = p.get("owner") or "Bilinmiyor"
        ow_idx = owner_to_idx.get(ow, 0)

        cards.append(
            {
                "name": p["name"],
                "owner": ow,
                "owner_idx": ow_idx,
                "pos": s.get("pos") or p["pos"] or "-",
                "team": p["team"],
                "inj": p["inj"],
                "slot": p["slot"],
                "pos_rank": resolved_rank,
                "rem_count": r["count"],
                "rem_detail": r["detail"],
                "rec_fp": t.get("rec_fp") if t.get("rec_fp") is not None else s.get("fp_pg"),
                "d_min": t.get("d_min") if t.get("d_min") is not None else 0.0,
                "min_rec3": t.get("min_rec3"),
                "min_seas": t.get("min_seas") if t.get("min_seas") is not None else 0.0,
                "usg_seas": t.get("usg_seas"),
                "usg_rec3": t.get("usg_rec3"),
                "d_usg": t.get("d_usg") if t.get("d_usg") is not None else 0.0,
                "badge": t.get("badge") or "🟡",
                "gp": s.get("gp", 0),
                "fp_pg": s.get("fp_pg", 0.0),
                "pts_pg": s.get("pts_pg", 0.0),
                "reb_pg": s.get("reb_pg", 0.0),
                "ast_pg": s.get("ast_pg", 0.0),
                "stl_pg": s.get("stl_pg", 0.0),
                "blk_pg": s.get("blk_pg", 0.0),
                "tov_pg": s.get("tov_pg", 0.0),
                "tpm_pg": s.get("tpm_pg", 0.0),
            }
        )

    unmatched = [p["name"] for p in all_roster if _norm_name(p["name"]) not in season_map]
    if unmatched:
        print(f"UYARI: Sezon verisi eslesmeyen {len(unmatched)} oyuncu (FP/G=0 sayildi): " + ", ".join(unmatched))

    pos_order = {"PG": 0, "SG": 1, "SF": 2, "PF": 3, "C": 4}

    def _primary_pos_rank(card_obj: dict) -> int:
        raw = (card_obj.get("pos") or "").upper()
        parts = [x.strip() for x in raw.split("/") if x.strip()]
        ranks = [pos_order[x] for x in parts if x in pos_order]
        return min(ranks) if ranks else 99

    cards.sort(key=lambda c: (_primary_pos_rank(c), -c["fp_pg"], c["name"].lower()))
    cards_html = "\n".join(_build_card_html(c) for c in cards)
    now = datetime.now().astimezone()
    gen_time = f"{now:%Y-%m-%d %H:%M} (UTC{now:%z})"

    initial_cards = cards

    total_players = len(initial_cards)
    healthy_cnt = sum(1 for c in initial_cards if (c.get("inj") or "Healthy").strip().lower() == "healthy")
    out_cnt = sum(1 for c in initial_cards if _is_out_status(c.get("inj") or ""))
    warn_cnt = max(0, total_players - healthy_cnt - out_cnt)
    total_rem_games = sum(int(c.get("rem_count") or 0) for c in initial_cards)
    avg_fp_pg = (sum(float(c.get("fp_pg") or 0.0) for c in initial_cards) / total_players) if total_players else 0.0

    team_options_html = ['<option value="ALL" selected="selected">Tüm Lig Takımları</option>']
    for idx, ow in enumerate(owners_order):
        team_options_html.append(f'<option value="{idx}">{html.escape(ow)}</option>')
    team_select_options = "\n          ".join(team_options_html)

    template_path = Path(__file__).with_name("dashboard_template.html")
    html_template = template_path.read_text(encoding="utf-8")

    doc = (
        html_template.replace("__LEAGUE_ID__", html.escape(str(sleeper_mcp.DEFAULT_LEAGUE_ID)))
        .replace("__GEN_TIME__", html.escape(gen_time))
        .replace("__ROSTER_STATUS__", html.escape(roster_status))
        .replace("__TOTAL_PLAYERS__", str(total_players))
        .replace("__AVG_FP_PG__", f"{avg_fp_pg:.1f}")
        .replace("__TOTAL_REM_GAMES__", str(total_rem_games))
        .replace("__HEALTHY_CNT__", str(healthy_cnt))
        .replace("__WARN_CNT__", str(warn_cnt))
        .replace("__OUT_CNT__", str(out_cnt))
        .replace("__TEAM_SELECT_OPTIONS__", team_select_options)
        .replace("__CARDS_HTML__", cards_html)
        .replace("__OWNER_NAMES_JSON__", _json_for_script(owners_order))
    )

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(doc, encoding="utf-8")

    trade_cards = [
        {
            "id": f"{c['owner_idx']}:{_norm_name(c['name'])}:{i}",
            "name": c["name"],
            "owner": c["owner"],
            "owner_idx": c["owner_idx"],
            "pos": c["pos"],
            "team": c["team"],
            "inj": c["inj"],
            "fp_pg": c["fp_pg"],
            "rec_fp": c["rec_fp"],
            "d_min": c.get("d_min", 0.0),
            "d_usg": c["d_usg"],
            "rem_count": c["rem_count"],
        }
        for i, c in enumerate(cards)
    ]

    trade_tpl_path = Path(__file__).with_name("trade_calculator_template.html")
    if trade_tpl_path.exists():
        trade_tpl = trade_tpl_path.read_text(encoding="utf-8")
        trade_doc = (
            trade_tpl.replace("__LEAGUE_ID__", html.escape(str(sleeper_mcp.DEFAULT_LEAGUE_ID)))
            .replace("__GEN_TIME__", html.escape(gen_time))
            .replace("__TRADE_PLAYERS_JSON__", _json_for_script(trade_cards))
            .replace("__OWNER_NAMES_JSON__", _json_for_script(owners_order))
            .replace("__DASHBOARD_FILE__", html.escape(out_file.name))
        )
        out_file.with_name("trade_calculator.html").write_text(trade_doc, encoding="utf-8")

    pr_tpl_path = Path(__file__).with_name("power_ranking_template.html")
    if pr_tpl_path.exists():
        pr_tpl = pr_tpl_path.read_text(encoding="utf-8")
        pr_doc = (
            pr_tpl.replace("__LEAGUE_ID__", html.escape(str(sleeper_mcp.DEFAULT_LEAGUE_ID)))
            .replace("__GEN_TIME__", html.escape(gen_time))
            .replace("__TREND_STATUS__", html.escape(trend_status))
            .replace("__TRADE_PLAYERS_JSON__", _json_for_script(trade_cards))
            .replace("__OWNER_NAMES_JSON__", _json_for_script(owners_order))
            .replace("__DASHBOARD_FILE__", html.escape(out_file.name))
        )
        out_file.with_name("power_ranking.html").write_text(pr_doc, encoding="utf-8")

    return out_file

        

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Sleeper NBA Fantasy lig panelini uretir.")
    ap.add_argument("--username", default="", help="Sleeper kullanici adi (varsayilan: sleeper_mcp.DEFAULT_USERNAME)")
    ap.add_argument("--league-id", default="", help="Sleeper lig ID (varsayilan: sleeper_mcp.DEFAULT_LEAGUE_ID)")
    ap.add_argument("--as-of", default="", help="Kalan mac hesabi icin tarih (YYYY-MM-DD)")
    ap.add_argument(
        "--trend-source",
        choices=["calculated", "official"],
        default="calculated",
        help="calculated: cdn.nba.com box score (USG%% BBRef yontemi, bulutta guvenli); official: stats.nba.com resmi USG_PCT",
    )
    ap.add_argument("--no-open", action="store_true", help="Tarayicida acma")
    args = ap.parse_args()

    generated = build_dashboard(
        as_of_date=args.as_of,
        username=args.username,
        league_id=args.league_id,
        trend_source=args.trend_source,
    )
    print(f"Dashboard olusturuldu: {generated}")
    if not args.no_open:
        webbrowser.open(generated.resolve().as_uri())
