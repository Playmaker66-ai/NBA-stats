import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from nba_api.live.nba.endpoints import scoreboard
from nba_api.stats.endpoints import (
    boxscoretraditionalv2,
    leaguegamefinder,
    leaguestandingsv3,
)
from nba_api.stats.static import teams

PARIS_TZ = ZoneInfo("Europe/Paris")
SEASON = "2026-27"
REQUEST_TIMEOUT = 90


def parse_minutes(min_str: str) -> float:
    if not min_str or ":" not in str(min_str):
        try:
            return float(min_str or 0)
        except ValueError:
            return 0.0
    parts = str(min_str).split(":")
    try:
        return round(int(parts[0]) + int(parts[1]) / 60.0, 1)
    except ValueError:
        return 0.0


def build_standings() -> list[dict]:
    try:
        standings_ep = leaguestandingsv3.LeagueStandingsV3(
            season=SEASON, timeout=REQUEST_TIMEOUT
        )
        data = standings_ep.get_normalized_dict().get("Standings", [])
    except Exception as e:
        print(f"[WARN] Standings indisponibles: {e}")
        return []

    result = []
    for row in data:
        abbr = row.get("TeamSlug", "").upper()[:3]
        team_info = next(
            (t for t in teams.get_teams() if t["id"] == row.get("TeamID")), None
        )
        if team_info:
            abbr = team_info["abbreviation"]
        wins = int(row.get("WINS", 0) or 0)
        losses = int(row.get("LOSSES", 0) or 0)
        pct = round(wins / (wins + losses), 3) if (wins + losses) > 0 else 0.0
        result.append(
            {
                "team": abbr,
                "name": row.get("TeamName", ""),
                "conf": "Est" if row.get("Conference") == "East" else "Ouest",
                "w": wins,
                "l": losses,
                "pct": pct,
                "home": row.get("HOME", "0-0"),
                "away": row.get("ROAD", "0-0"),
                "streak": row.get("strCurrentStreak", "-"),
                "diff": float(row.get("DiffPoints", 0) or 0),
            }
        )
    result.sort(key=lambda x: (-x["pct"], -x["w"]))
    return result


def build_games_and_player_logs() -> tuple[list[dict], list[dict], dict[str, list[dict]]]:
    games_map: dict[str, dict] = {}
    h2h_pair_history: dict[str, list[dict]] = defaultdict(list)

    try:
        gf = leaguegamefinder.LeagueGameFinder(
            season_nullable=SEASON, league_id_nullable="00", timeout=REQUEST_TIMEOUT
        )
        df = gf.get_data_frames()[0]
    except Exception as e:
        print(f"[WARN] GameFinder indisponible: {e}")
        return [], [], {}

    for _, row in df.iterrows():
        gid = str(row["GAME_ID"])
        matchup = str(row["MATCHUP"])
        team_abbr = str(row["TEAM_ABBREVIATION"])
        pts = int(row["PTS"] or 0)
        game_date = str(row["GAME_DATE"])[:10]
        is_home = " vs. " in matchup
        opp_abbr = matchup.split(" vs. ")[1] if is_home else matchup.split(" @ ")[1]

        if gid not in games_map:
            games_map[gid] = {
                "id": gid,
                "date": game_date,
                "status": "FINAL",
                "homeTeam": team_abbr if is_home else opp_abbr,
                "awayTeam": opp_abbr if is_home else team_abbr,
                "homeScore": pts if is_home else None,
                "awayScore": None if is_home else pts,
                "mvp": "",
            }
        else:
            if is_home:
                games_map[gid]["homeTeam"] = team_abbr
                games_map[gid]["homeScore"] = pts
            else:
                games_map[gid]["awayTeam"] = team_abbr
                games_map[gid]["awayScore"] = pts

    player_logs_by_player: dict[str, list[dict]] = defaultdict(list)
    finished_games = sorted(
        [
            g
            for g in games_map.values()
            if g["homeScore"] is not None and g["awayScore"] is not None
        ],
        key=lambda x: x["date"],
        reverse=True,
    )

    for g in finished_games[:50]:
        gid = g["id"]
        try:
            box = boxscoretraditionalv2.BoxScoreTraditionalV2(
                game_id=gid, timeout=REQUEST_TIMEOUT
            )
            p_df = box.get_data_frames()[0]
            time.sleep(0.7)
        except Exception as e:
            print(f"[WARN] Boxscore ignore pour {gid}: {e}")
            continue

        top_pts = 0
        mvp_label = ""
        for _, p in p_df.iterrows():
            mins = parse_minutes(p.get("MIN", "0:00"))
            if mins <= 0:
                continue
            pts = int(p.get("PTS") or 0)
            reb = int(p.get("REB") or 0)
            ast = int(p.get("AST") or 0)
            fg3m = int(p.get("FG3M") or 0)
            stl = int(p.get("STL") or 0)
            blk = int(p.get("BLK") or 0)
            p_name = str(p.get("PLAYER_NAME") or "")
            p_team = str(p.get("TEAM_ABBREVIATION") or "")
            is_starter = bool(p.get("START_POSITION"))

            if pts > top_pts:
                top_pts = pts
                mvp_label = f"{p_name} ({pts} pts)"

            double_cats = sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10)
            dd = 1 if double_cats >= 2 else 0
            td = 1 if double_cats >= 3 else 0

            is_home = p_team == g["homeTeam"]
            opp = g["awayTeam"] if is_home else g["homeTeam"]

            player_logs_by_player[p_name].append(
                {
                    "player": p_name,
                    "team": p_team,
                    "starter": is_starter,
                    "opp": opp,
                    "home": is_home,
                    "b2b": False,
                    "date": g["date"][5:],
                    "min": mins,
                    "pts": pts,
                    "reb": reb,
                    "ast": ast,
                    "fg3m": fg3m,
                    "stl": stl,
                    "blk": blk,
                    "dd": dd,
                    "td": td,
                }
            )
        g["mvp"] = mvp_label

        pair_key = "|".join(sorted([g["homeTeam"], g["awayTeam"]]))
        h2h_pair_history[pair_key].append(
            {
                "date": g["date"],
                "home": g["homeTeam"],
                "away": g["awayTeam"],
                "homePts": g["homeScore"],
                "awayPts": g["awayScore"],
            }
        )

    try:
        sb = scoreboard.ScoreBoard(timeout=REQUEST_TIMEOUT).get_dict()
        for game in sb.get("scoreboard", {}).get("games", []):
            status_code = game.get("gameStatus", 1)
            if status_code < 3:
                home_tri = game["homeTeam"]["teamTricode"]
                away_tri = game["awayTeam"]["teamTricode"]
                games_map[game["gameId"]] = {
                    "id": game["gameId"],
                    "date": datetime.now(PARIS_TZ).strftime("%Y-%m-%d"),
                    "time": "Soirée NBA",
                    "status": "UPCOMING",
                    "homeTeam": home_tri,
                    "awayTeam": away_tri,
                    "line": "À venir",
                    "total": "-",
                }
    except Exception as e:
        print(f"[WARN] Scoreboard indisponible: {e}")

    players_out = []
    for idx, (p_name, logs) in enumerate(player_logs_by_player.items(), start=1):
        logs_sorted = sorted(logs, key=lambda x: x["date"])
        latest = logs_sorted[-1]
        avg_min = round(sum(x["min"] for x in logs_sorted) / len(logs_sorted), 1)
        players_out.append(
            {
                "id": f"p_{idx}",
                "name": p_name,
                "team": latest["team"],
                "pos": "NBA",
                "starter": latest["starter"],
                "avgMin": avg_min,
                "nextOpp": latest["opp"],
                "nextHome": latest["home"],
                "nextB2B": False,
                "games": logs_sorted[-12:],
            }
        )

    h2h_out = {}
    for pair_key, items in h2h_pair_history.items():
        items_sorted = sorted(items, key=lambda x: x["date"], reverse=True)[:5]
        h2h_out[pair_key] = items_sorted

    all_games_sorted = sorted(
        games_map.values(), key=lambda x: x["date"], reverse=True
    )[:60]

    return all_games_sorted, players_out, h2h_out


def main() -> None:
    standings = build_standings()
    games, players, h2h = build_games_and_player_logs()
    payload = {
        "updatedAt": datetime.now(PARIS_TZ).strftime("%d/%m/%Y à %H:%M")
        + " (Auto 09h)",
        "generatedUtc": datetime.now(timezone.utc).isoformat(),
        "standings": standings,
        "games": games,
        "players": players,
        "h2h": h2h,
    }
    with open("nba_data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print("nba_data.json genere avec succes.")


if __name__ == "__main__":
    main()
