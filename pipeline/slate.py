"""Today's men's D1 slate: ESPN scoreboard x The Odds API consensus spread.

Two feeds, joined on team identity:

**ESPN** (`site.api.espn.com/.../mens-college-basketball/scoreboard?dates=YYYYMMDD
&groups=50&limit=500`, the pattern `hoops.scrape.espn` uses, no key) is the spine
for one ET date: `game_id`, both ESPN team ids and names, tip time, the neutral
flag, the conference-game flag, AP ranks, and the live status. `groups=50` is
ESPN's D1 group, so the endpoint is already restricted to D1 *games* - but a D1
team's guarantee game against a non-D1 opponent still appears, which is why
`d1_vs_d1` is checked against `teams_<season>.parquet` from the mini lake.

**The Odds API** (`/v4/sports/basketball_ncaab/odds`, `THEODDS_API_KEY`) is the
price. One call with `markets=spreads&regions=us` costs 1 credit; the response is
cached per ET date under `$MODEL_EDGE_DATA/cache/theodds/`, so a re-run the same
day is free, and the `x-requests-*` credit headers from the last live call are
recorded in `quota()` exactly as `hoops.scrape.theodds` does.

The price taken is the **median spread across books** - the robust consensus, not
one book's number - recorded as `book = "consensus(n)"` with the contributing
books listed in `books`. When only one book has the game the number is that
book's and `book` is its key.

Candidates (the shortlist the model is actually fitted for) are games that are
**lined, D1-vs-D1, not yet tipped, and `|spread| <= 14`**. Fourteen is a
deliberate buffer over the rule's `|spread| <= 12`: the price moves between the
pull and tip-off, and a game that crosses the ceiling later should be a labelled
near-miss, not a game the pipeline never looked at.

Not-yet-tipped is a hard requirement for a candidate, because The Odds API serves
*live* spreads for games in progress and a live number is not a pregame price.
A nightly run belongs in the morning ET; `slate_size` always reports the whole
ET slate regardless.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from . import config, http, names

ESPN_SCOREBOARD = ("https://site.api.espn.com/apis/site/v2/sports/basketball/"
                   "mens-college-basketball/scoreboard")
D1_GROUP = "50"
THEODDS = "https://api.the-odds-api.com/v4/sports/basketball_ncaab/odds"

#: candidate spread buffer; the rule's own ceiling is 12
SPREAD_BUFFER = 14.0


class NoSlate(Exception):
    """No games on the ET date, or ESPN would not answer. A hard failure."""


# ---------------------------------------------------------------- types

@dataclass
class Game:
    """One ESPN event, optionally priced."""

    game_id: int
    tip_utc: str
    tip_et: str
    season: int
    neutral: bool
    conf_game: bool
    status: str                      # "pre" | "in" | "post"
    home: dict = field(default_factory=dict)   # team_id, name, conf, rank
    away: dict = field(default_factory=dict)
    home_score: int | None = None
    away_score: int | None = None
    line_home: float | None = None   # home-relative, negative = home favored
    book: str | None = None
    books: list[str] = field(default_factory=list)
    d1_vs_d1: bool = True

    @property
    def lined(self) -> bool:
        return self.line_home is not None

    @property
    def tipped(self) -> bool:
        return self.status != "pre"

    def is_candidate(self, buffer: float = SPREAD_BUFFER) -> bool:
        return (self.lined and self.d1_vs_d1 and not self.tipped
                and abs(float(self.line_home)) <= buffer)

    def team_json(self, side: str) -> dict:
        t = self.home if side == "home" else self.away
        return {"team_id": t.get("team_id"), "name": t.get("name"),
                "conf": t.get("conf"), "rank": t.get("rank")}


# ---------------------------------------------------------------- ESPN

def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def espn_scoreboard(day: date, refresh: bool = True) -> dict:
    """Raw scoreboard JSON for one ET date. `refresh` because statuses move."""
    key = day.strftime("%Y%m%d")
    c = http.Client("espn")
    return c.get_json(ESPN_SCOREBOARD,
                      {"dates": key, "groups": D1_GROUP, "limit": 500},
                      cache_key=f"mbb_scoreboard_{key}", refresh=refresh)


def _conf_map(season: int) -> dict[int, str]:
    """`{espn_team_id -> conference label}` from the mini lake's D1 team file."""
    p = config.raw_dir() / f"teams_{season}.parquet"
    if not p.exists():
        return {}
    t = pd.read_parquet(p)
    if "conference" not in t.columns:
        return {}
    return {int(i): (str(c) if c else None)
            for i, c in zip(t["team_id"], t["conference"])}


def _d1_ids(season: int) -> set[int]:
    p = config.raw_dir() / f"teams_{season}.parquet"
    if not p.exists():
        return set()
    return set(pd.read_parquet(p, columns=["team_id"])["team_id"].dropna().astype(int))


def espn_games(day: date, refresh: bool = True) -> tuple[list[Game], dict[int, dict]]:
    """Parse one ET date's scoreboard into `Game`s plus a team-name index.

    The index feeds `names.Matcher`; it is keyed by ESPN team id and carries the
    several name spellings ESPN publishes for each competitor.
    """
    data = espn_scoreboard(day, refresh=refresh)
    events = data.get("events") or []
    if not events:
        raise NoSlate(f"ESPN lists no men's D1 events for {day.isoformat()}")
    season = config.season_of(day)
    confs, d1 = _conf_map(season), _d1_ids(season)
    out: list[Game] = []
    teams: dict[int, dict] = {}
    for ev in events:
        comp = (ev.get("competitions") or [{}])[0]
        stype = ((comp.get("status") or ev.get("status") or {}).get("type") or {})
        sides: dict[str, dict] = {}
        for c in comp.get("competitors", []):
            t = c.get("team") or {}
            tid = _int(t.get("id"))
            if tid is None:
                continue
            teams.setdefault(tid, {
                "display": t.get("displayName"), "location": t.get("location"),
                "mascot": t.get("name"), "short": t.get("shortDisplayName"),
                "abbrev": t.get("abbreviation")})
            rank = _int((c.get("curatedRank") or {}).get("current"))
            sides[str(c.get("homeAway"))] = {
                "team_id": tid,
                "name": t.get("shortDisplayName") or t.get("displayName"),
                "conf": confs.get(tid),
                "rank": rank if rank and rank < 99 else None,
                "score": _int(c.get("score")),
            }
        if "home" not in sides or "away" not in sides:
            continue
        tip = str(ev.get("date") or "")
        tip_dt = datetime.fromisoformat(tip.replace("Z", "+00:00")) if tip else None
        gid = _int(ev.get("id"))
        if gid is None:
            continue
        both_d1 = (not d1) or (sides["home"]["team_id"] in d1
                               and sides["away"]["team_id"] in d1)
        state = str(stype.get("state") or "pre")
        out.append(Game(
            game_id=gid, tip_utc=tip,
            tip_et=tip_dt.astimezone(config.ET).isoformat() if tip_dt else "",
            season=_int((ev.get("season") or {}).get("year")) or season,
            neutral=bool(comp.get("neutralSite")),
            conf_game=bool(comp.get("conferenceCompetition")),
            status=state,
            home={k: v for k, v in sides["home"].items() if k != "score"},
            away={k: v for k, v in sides["away"].items() if k != "score"},
            home_score=None if state == "pre" else sides["home"]["score"],
            away_score=None if state == "pre" else sides["away"]["score"],
            d1_vs_d1=both_d1))
    return out, teams


# ---------------------------------------------------------------- The Odds API

def theodds_spreads(day: date, refresh: bool = False) -> list[dict]:
    """Raw odds payload, cached per ET date (1 credit on the first live call)."""
    key = config.odds_api_key()
    if not key:
        return []
    c = http.Client("theodds")
    return c.get_json(THEODDS,
                      {"apiKey": key, "regions": "us", "markets": "spreads",
                       "oddsFormat": "american"},
                      cache_key=f"mbb_spreads_{day.isoformat()}", refresh=refresh)


def quota() -> dict[str, str]:
    """Credit headers from the last live odds call (`{}` when served from cache)."""
    return http.last_quota()


def _book_spreads(game: dict) -> dict[str, tuple[float, float]]:
    """`{book -> (home_point, away_point)}` for one odds-feed game."""
    out: dict[str, tuple[float, float]] = {}
    home, away = game.get("home_team"), game.get("away_team")
    for bk in game.get("bookmakers") or []:
        pts: dict[str, float] = {}
        for mk in bk.get("markets") or []:
            if mk.get("key") != "spreads":
                continue
            for o in mk.get("outcomes") or []:
                if o.get("point") is None:
                    continue
                pts[str(o.get("name"))] = float(o["point"])
        if home in pts and away in pts:
            out[str(bk.get("key"))] = (pts[home], pts[away])
    return out


def _days_off(commence: str | None, day: date) -> int | None:
    """How many ET days after `day` an odds-feed tip falls; None when unparseable."""
    if not commence:
        return None
    try:
        dt = datetime.fromisoformat(str(commence).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt.astimezone(config.ET).date() - day).days


def attach_lines(games: list[Game], teams: dict[int, dict], day: date,
                 refresh: bool = False, verbose: bool = True) -> dict:
    """Match the odds feed onto the ESPN games and set `line_home`/`book`.

    Returns a small report: how many odds games were seen, matched, and why the
    rest were not. Orientation is verified against ESPN rather than trusted: when
    the odds feed's home/away is the reverse of ESPN's (which happens at neutral
    sites) the spread is flipped with the orientation.
    """
    payload = theodds_spreads(day, refresh=refresh)
    by_pair = {(g.home["team_id"], g.away["team_id"]): g for g in games}
    m = names.Matcher(teams)
    rep = {"odds_games": len(payload), "matched": 0, "flipped": 0,
           "unmatched_name": 0, "no_espn_game": 0, "off_date": 0,
           "how": {}, "unmatched": []}
    # The feed runs days ahead, and the matcher's index is built from *this* date's
    # competitors, so a tomorrow game legitimately cannot resolve. Today's games are
    # matched first and the unresolved-name report is taken from that pass alone;
    # the day-after pass still runs (ESPN files a late West-coast tip under today)
    # but its misses are expected, not a crosswalk gap.
    buckets: dict[int, list[dict]] = {0: [], 1: []}
    for og in payload:
        off = _days_off(og.get("commence_time"), day)
        if off is None or off in buckets:
            buckets[0 if off is None else off].append(og)
        else:
            rep["off_date"] += 1

    def run(batch: list[dict]) -> None:
        for og in batch:
            spreads = _book_spreads(og)
            if not spreads:
                continue
            hid, how_h = m.match(str(og.get("home_team")))
            aid, how_a = m.match(str(og.get("away_team")))
            if hid is None or aid is None:
                rep["unmatched_name"] += 1
                continue
            g = by_pair.get((hid, aid))
            flip = False
            if g is None:
                g = by_pair.get((aid, hid))
                flip = g is not None
            if g is None:
                rep["no_espn_game"] += 1
                continue
            pts = [p[1] if flip else p[0] for p in spreads.values()]
            g.line_home = float(statistics.median(pts))
            g.books = sorted(spreads)
            g.book = g.books[0] if len(g.books) == 1 else f"consensus({len(g.books)})"
            rep["matched"] += 1
            rep["flipped"] += int(flip)
            for h in (how_h, how_a):
                key = h.split(":")[0]
                rep["how"][key] = rep["how"].get(key, 0) + 1

    run(buckets[0])
    rep["unmatched"] = sorted(set(m.unmatched))        # today's misses only
    rep["unmatched_name_today"] = rep["unmatched_name"]
    run(buckets[1])
    if verbose:
        print(f"[slate] odds: {rep['matched']}/{rep['odds_games']} matched "
              f"({rep['flipped']} re-oriented), {len(rep['unmatched'])} of today's "
              "names unresolved")
    return rep


# ---------------------------------------------------------------- the slate

def build(day: date | None = None, refresh_odds: bool = False,
          verbose: bool = True) -> dict:
    """The full slate for one ET date.

    Returns `{"date", "games", "candidates", "slate_size", "odds", "quota"}`.
    Raises `NoSlate` when ESPN has nothing - the one hard failure of the night.
    """
    day = config.parse_date(day)
    games, teams = espn_games(day)
    odds_rep = attach_lines(games, teams, day, refresh=refresh_odds, verbose=verbose)
    cands = [g for g in games if g.is_candidate()]
    if verbose:
        n_pre = sum(1 for g in games if not g.tipped)
        print(f"[slate] {day}: {len(games)} games ({n_pre} pre-tip), "
              f"{sum(1 for g in games if g.lined)} lined, {len(cands)} candidates")
    return {"date": day, "games": games, "candidates": cands,
            "slate_size": len(games), "odds": odds_rep, "quota": quota()}


def main() -> None:                                    # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline.slate")
    ap.add_argument("--date")
    ap.add_argument("--refresh-odds", action="store_true")
    a = ap.parse_args()
    s = build(a.date, refresh_odds=a.refresh_odds)
    for g in s["candidates"]:
        print(f"  {g.game_id} {g.away['name']:>22} @ {g.home['name']:<22} "
              f"{g.line_home:+5.1f} [{g.book}]  tip {g.tip_et[11:16]} ET")
    print(f"slate_size={s['slate_size']} candidates={len(s['candidates'])} "
          f"quota={s['quota'] or 'cached'}")


if __name__ == "__main__":                             # pragma: no cover
    main()
