"""nba_trends + dashboard entegrasyon testi (sentetik cdn.nba.com verisi, ag gerektirmez)."""
import json, pathlib, re, shutil, sys, types, unicodedata
sys.path.insert(0, ".")
import nba_trends as nt

def norm(n):
    t = "".join(c for c in unicodedata.normalize("NFKD", n) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", t.lower()).split())

def mk_player(pid, name, mins, pts=0, reb=0, ast=0, stl=0, blk=0, tov=0, fg3=0, fga=0, fta=0):
    m = f"PT{int(mins):02d}M{int(round((mins%1)*60)):02d}.00S"
    return {"personId": pid, "name": name, "statistics": {
        "minutes": m, "points": pts, "reboundsTotal": reb, "assists": ast, "steals": stl, "blocks": blk,
        "turnovers": tov, "threePointersMade": fg3, "fieldGoalsAttempted": fga, "freeThrowsAttempted": fta}}

def team(tri, star, tm_fga=90, tm_fta=25, tm_tov=15):
    s = star["statistics"]; rest = 240 - nt.parse_minutes(s["minutes"])
    filler = mk_player(901, f"Filler {tri}", 0, fga=tm_fga - s["fieldGoalsAttempted"],
                       fta=tm_fta - s["freeThrowsAttempted"], tov=tm_tov - s["turnovers"])
    filler["statistics"]["minutes"] = f"PT{int(rest):02d}M{int(round((rest%1)*60)):02d}.00S"
    dnp = mk_player(7777, "Bench Guy", 0); dnp["statistics"]["minutes"] = "PT00M00.00S"
    return {"teamTricode": tri, "players": [star, filler, dnp], "statistics": {"turnoversTotal": tm_tov}}

LUKA = [
    ("0022600001", "2026-11-20", (30, 20, 5, 5, 1, 0, 3, 2, 16, 4)),
    ("0022600002", "2026-11-22", (32, 28, 6, 8, 2, 0, 4, 3, 20, 8)),
    ("0022600003", "2026-11-24", (36, 30, 10, 10, 1, 1, 5, 4, 22, 10)),   # triple-double
    ("0022600004", "2026-11-26", (38, 45, 7, 6, 2, 0, 6, 5, 28, 12)),     # 40+ bonus
    ("0022600005", "2026-11-27", (0, 0, 0, 0, 0, 0, 0, 0, 0, 0)),         # DNP
]
sched = {"leagueSchedule": {"gameDates": []}}; boxes = {}
for gid, date, st in LUKA:
    mins, pts, reb, ast, stl, blk, tov, fg3, fga, fta = st
    sched["leagueSchedule"]["gameDates"].append({"gameDate": date, "games": [
        {"gameId": gid, "gameStatus": 3, "gameDateEst": date + "T00:00:00Z",
         "homeTeam": {"teamTricode": "LAL"}, "awayTeam": {"teamTricode": "MEM"}}]})
    if mins:
        home = team("LAL", mk_player(1629029, "Luka Dončić", mins, pts, reb, ast, stl, blk, tov, fg3, fga, fta))
    else:
        home = {"teamTricode": "LAL", "players": [mk_player(1629029, "Luka Dončić", 0), mk_player(901, "Filler LAL", 48)], "statistics": {}}
    away = {"teamTricode": "MEM", "players": [mk_player(555, "Other Guy", 48, 10, 5, 5, fga=10, fta=2, tov=2)], "statistics": {}}
    boxes[gid] = {"game": {"gameId": gid, "homeTeam": home, "awayTeam": away}}
sched["leagueSchedule"]["gameDates"].append({"gameDate": "2026-11-27", "games": [
    {"gameId": "0012600099", "gameStatus": 3, "gameDateEst": "2026-11-27", "homeTeam": {"teamTricode": "LAL"}, "awayTeam": {"teamTricode": "MEM"}},
    {"gameId": "0022600100", "gameStatus": 2, "gameDateEst": "2026-11-28", "homeTeam": {"teamTricode": "LAL"}, "awayTeam": {"teamTricode": "MEM"}}]})

calls = []
def fake_http(url, timeout=20, retries=2):
    calls.append(url)
    if url == nt.SCHEDULE_URL: return sched
    gid = url.rsplit("_", 1)[1].replace(".json", "")
    if gid not in boxes: raise RuntimeError("404")
    return boxes[gid]
nt._http_json = fake_http
shutil.rmtree("out", ignore_errors=True)
cache = pathlib.Path("out/box_cache.json")

# 1) hesap dogrulugu
recs, info = nt.build_trend_records(cache, 3, None, norm)
L = recs["luka doncic"]
played = [g for g in LUKA if g[2][0] > 0]
def usg(games):
    mp = sum(g[2][0] for g in games); num = sum(g[2][8] + 0.44*g[2][9] + g[2][6] for g in games)
    return 100*num*(len(games)*48)/(mp*len(games)*(90 + 0.44*25 + 15))
def fp(st):
    _, pts, reb, ast, stl, blk, tov, fg3, _, _ = st
    cats = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
    return pts*.5 + reb + ast + 2*stl + 2*blk - tov + .5*fg3 + (cats >= 2) + 2*(cats >= 3) + 2*(pts >= 40)
assert L["gp"] == 4 and L["gp_rec"] == 3
assert abs(L["min_seas"] - 34.0) < 0.06 and abs(L["min_rec3"] - 35.33) < 0.06
assert abs(L["usg_seas"] - usg(played)) < 0.06 and abs(L["usg_rec3"] - usg(played[-3:])) < 0.06
assert abs(L["rec_fp"] - sum(fp(g[2]) for g in played[-3:]) / 3) < 0.01
assert "bench guy" not in recs
print("1) MIN / USG% / FP el hesabiyla eslesti:", {k: L[k] for k in ("min_seas", "min_rec3", "d_min", "usg_seas", "usg_rec3", "d_usg", "rec_fp")})

# 2) cache
calls.clear()
r2, i2 = nt.build_trend_records(cache, 3, None, norm)
assert i2["fetched"] == 0 and not any("boxscore_" in c for c in calls) and r2["luka doncic"] == L
print("2) cache: ikinci calistirmada 0 box score istegi")

# 3) tek mac 404
cache.unlink(); saved = boxes.pop("0022600002")
r3, i3 = nt.build_trend_records(cache, 3, None, norm)
assert i3["failed"] == 1 and i3["fetched"] == 4 and r3["luka doncic"]["gp"] == 3
boxes["0022600002"] = saved
print("3) tek mac hatasi tolere edildi:", i3)

# 4) fikstur hatasi -> cache ile devam
cache.unlink(); nt.build_trend_records(cache, 3, None, norm)
nt._http_json = lambda url, timeout=20, retries=2: (_ for _ in ()).throw(RuntimeError("timeout")) if url == nt.SCHEDULE_URL else fake_http(url)
r4, i4 = nt.build_trend_records(cache, 3, None, norm)
assert i4["schedule_ok"] is False and "luka doncic" in r4
nt._http_json = fake_http
print("4) fikstur hatasinda cache ile devam")

# 5) dashboard entegrasyonu
shutil.rmtree("out", ignore_errors=True)
m = types.ModuleType("sleeper_mcp"); m.DEFAULT_USERNAME = "goldenstein3"; m.DEFAULT_LEAGUE_ID = "1"
roster = "=== TAKIM: goldenstein3 [BENIM KADROM] ===\nStarters: Luka Dončić (PG/SG, LAL)\n=== TAKIM: stretcher20 ===\nStarters: Jusuf Nurkić (C, UTA)\n"
season = ("- Luka Doncic (PG/SG, LAL) | GP: 10 | Toplam FP: 500.0 | Mac Basi FP: 50.0 | PTS:300 REB:80 AST:90 STL:15 BLK:5 TO:35 TPM:30\n"
          "- Jusuf Nurkic (C, UTA) | GP: 10 | Toplam FP: 250.0 | Mac Basi FP: 25.0 | PTS:120 REB:100 AST:30 STL:8 BLK:10 TO:20 TPM:2")
def official_called(*a, **k): raise AssertionError("official arac cagrilmamali")
m.get_my_roster_and_league = lambda *a, **k: roster; m.get_sleeper_season_totals = lambda *a, **k: season
m.get_role_usage_trends = official_called; m.get_remaining_games_this_week = lambda *a, **k: "- LAL: 2 mac | Pzt, Car"
sys.modules["sleeper_mcp"] = m
import dashboard
dashboard.build_dashboard("out/dashboard.html")
pr = pathlib.Path("out/power_ranking.html").read_text(encoding="utf-8")
m_pr = re.search(r"Trend:[^<]*", pr)
print("5) PR durum:", m_pr.group(0) if m_pr else "Trend etiketi bulunamadi")
P = json.loads(re.search(r"const PLAYERS = (\[.*?\]);\s*\n", pr, re.S).group(1))
luka = next(p for p in P if p["name"].startswith("Luka"))
nurk = next(p for p in P if p["name"].startswith("Jusuf"))
assert luka["d_min"] == 1.3 and luka["d_usg"] == 2.1 and luka["rec_fp"] == 35.5
assert nurk["d_min"] == 0.0     # box score'da yok -> trend yok, sezon FP'ye duser
d = pathlib.Path("out/dashboard.html").read_text(encoding="utf-8")
assert "35.3" in d and ("🟡" in d or "🟢" in d)
print("   Luka:", {k: luka[k] for k in ("rec_fp", "d_min", "d_usg")}, "| Nurkic:", {k: nurk[k] for k in ("rec_fp", "d_min", "d_usg")})
print("TUM TESTLER GECTI")
