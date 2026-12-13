"""The availability rules of `docs/CONTRACT.md`, encoded verbatim.

The rules
---------
From the contract, unchanged:

1. **Report exists**: `out`/`doubtful` -> OUT; `questionable` -> OUT **iff** the
   player did NOT play the team's previous game; `probable`/`available` ->
   AVAILABLE.
2. **No report** (or `no_report`): OUT **iff** season `mpg > 20` AND the player
   did not play the team's previous game. Else AVAILABLE.

"Played previous game" = `minutes > 0` in the team's most recent **completed**
game, from the ESPN player box. A player with no row at all in that game did not
play it - ESPN lists the whole dressed roster, so an absent row is itself the
signal.

Rule 2 is also the **proxy mode** of the whole pipeline: when
`pipeline.injuries` is unavailable or fails, every team-game is evaluated under
rule 2 alone and every OUT carries `source = "proxy"`. Rule 1's OUTs carry
`source = "report"`. Both land in the same list, which is what the day JSON's
`injuries` array is.

The two adjustment terms
------------------------
`pipeline/docs` restates the arithmetic; this is where it lives.

*Net absent minute share.* For each side, the sum of `trailing_min_share` over
its OUT **rotation** players, where - following `hoops.exp.foresight`, which is
what the -5.94 slope was fitted against -

    trailing_min_share = (player's minutes over the team's last <=8 completed
                          games) / (all players' minutes over those same games)

and a "rotation player" is one with `trailing_min_share >= 0.10` over at least 3
appearances in that window. A deep-bench absence contributes zero, by
construction, because that is how the coefficient was calibrated.
`net_abs_share = home share - away share`, so a positive value means the **home**
side is the more shorthanded one.

*Player impact.* `hoops.exp.strategy` gets its `player_delta` by running the
`pbox` model twice (with and without the out list) and differencing, which needs
the whole player-box engine. The contract asks instead for a
`ratings_box`-derived term, so this module computes the equivalent quantity from
the committed snapshot at `pipeline/data/player_impact.parquet`:

    team_delta = SLOTS * (PACE / 100) * sum_out w_i * (replacement - net_impact_i)
    player_delta = team_delta_home - team_delta_away

`net_impact` is in points per 100 possessions **per floor slot** above league
average, so a rotation averaging +1.0 a slot is a +5-per-100 team
(`SLOTS = 5`); `PACE / 100` converts per-100 to points of one game's margin. The
out player's minutes are taken by a replacement rated at the snapshot's 10th
percentile rather than redistributed to the stars, which is the conservative
reading. A player with no rating in the snapshot is treated as league average
(0.0).

*The adjustment.* The published constants of
`hoops.exp.strategy` (`SCALAR_SLOPE`, `PLAYER_W`), reproduced here so this
module is self-contained and a test can pin them:

    availability_term = -5.94 * net_abs_share + 0.170 * player_delta

in points of **home** margin. `bets.py` adds it to the core-3 mean and applies
the gate. Note that cbb-rapm's own report (`strategy.md` section 6.1) says the
-5.94 over-corrects by roughly 30 % on 2015+ data and that "the gate, not the
addend, carries the result" - the constants are shipped as published anyway,
because the rule was pre-committed with them.

The injuries seam
-----------------
`pipeline/injuries.py` is owned by another agent. This module only knows its
signature:

    fetch_injury_reports(games: list[dict], day: datetime.date)
        -> list[{"game_id": int,
                 "reports": [{"team_id": int, "player": str,
                              "status": "out|doubtful|questionable|probable|"
                                        "available|no_report",
                              "note": str}]}]
        | None

where each `games` entry is
`{"game_id", "home_team_id", "away_team_id", "home_name", "away_name", "tip_et"}`.
Returning `None`, raising, or not existing at all all degrade the run to
`injury_mode = "proxy_only"`; nothing here ever fails because of it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from . import config

# ---------------------------------------------------------------- constants

#: hoops.exp.strategy.SCALAR_SLOPE - points of home margin per unit of net share
SCALAR_SLOPE = -5.94
#: hoops.exp.strategy.PLAYER_W - weight on the player-impact differential
PLAYER_W = 0.170

#: hoops.exp.foresight's rotation definition, which -5.94 was fitted against
WINDOW_GAMES = 8
ROTATION_MIN_SHARE = 0.10
ROTATION_MIN_GAMES = 3

#: rule 2's minutes threshold, from the contract
PROXY_MPG = 20.0

#: the rule's availability gate, in points of home margin (`bets.GATE_MIN`)
GATE_MIN = 0.5

#: five floor slots; `net_impact` is per-slot points per 100 possessions
SLOTS = 5.0
#: league possessions per game (hoops.exp.models.effridge anchors log-pace at 68)
PACE = 69.0
#: a replacement body is the snapshot's 10th percentile
REPLACEMENT_PCT = 10.0

STATUS_OUT = ("out", "doubtful")
STATUS_IN = ("probable", "available")
STATUS_Q = ("questionable",)


# ---------------------------------------------------------------- types

@dataclass
class Absence:
    """One player ruled out for one team, in the day JSON's shape."""

    team: str                       # "home" | "away"
    team_id: int
    athlete_id: int | None
    player: str
    mpg: float
    min_share: float
    net_impact: float
    source: str                     # "report" | "proxy"
    note: str
    rotation: bool

    def to_json(self) -> dict:
        return {"team": self.team, "player": self.player,
                "mpg": round(float(self.mpg), 1), "status": "out",
                "source": self.source, "note": self.note}


@dataclass
class GameAvailability:
    """Both sides' OUT lists and the resulting adjustment for one game."""

    game_id: int
    absences: list[Absence] = field(default_factory=list)
    abs_share_home: float = 0.0
    abs_share_away: float = 0.0
    player_delta: float = 0.0
    mode: str = "proxy"             # "report" when a report covered this game
    #: the injury desk reached this game at all (an empty report still counts)
    checked: bool = False

    @property
    def net_abs_share(self) -> float:
        return self.abs_share_home - self.abs_share_away

    @property
    def term(self) -> float:
        """`availability_term`: points of home margin."""
        return SCALAR_SLOPE * self.net_abs_share + PLAYER_W * self.player_delta

    def injuries_json(self) -> list[dict]:
        return [a.to_json() for a in sorted(self.absences, key=lambda a: -a.mpg)]


# ---------------------------------------------------------------- names

_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-zA-Z ]+", " ", s).lower()
    return " ".join(w for w in s.split() if w not in _SUFFIX)


def name_keys(s: str) -> set[str]:
    """Keys a roster name can be matched on, incl. the `J. Smith` initial form."""
    f = _fold(s)
    if not f:
        return set()
    parts = f.split()
    keys = {f}
    if len(parts) >= 2:
        keys.add(f"{parts[0][0]} {parts[-1]}")        # "j smith"
        keys.add(parts[-1])                           # bare surname, last resort
    return keys


# ---------------------------------------------------------------- box data

class TeamSeason:
    """Per-team current-season player facts: mpg, last game, trailing shares.

    Built once per run from the mini lake's `player_box_<season>.parquet`, which
    carries one row per *dressed* player per game (`did_not_play` marks the ones
    in street clothes) - so the same file answers "what is his mpg", "did he play
    the last one", and "what share of the trailing minutes is his".

    `rosters_<season>.parquet` is unioned on top so `table()` is the **full**
    roster, not just the players who have logged minutes. The injury desk needs
    that: its own rule forbids reporting a player who is not on the roster it was
    handed, so a trimmed roster silently suppresses real findings. It costs the
    availability rules nothing - a roster-only player has `mpg = 0` and so can
    never trip rule 2's 20-minute threshold on his own.
    """

    def __init__(self, season: int, as_of: date, raw_dir=None):
        self.season = int(season)
        self.as_of = pd.Timestamp(as_of)
        raw = config.raw_dir() if raw_dir is None else raw_dir
        p = raw / f"player_box_{self.season}.parquet"
        cols = ["game_id", "game_date", "athlete_id", "athlete_display_name",
                "team_id", "minutes", "did_not_play"]
        if not p.exists():
            self.box = pd.DataFrame(columns=cols)
        else:
            b = pd.read_parquet(p, columns=cols)
            b["game_date"] = pd.to_datetime(b["game_date"]).dt.normalize()
            b = b[b["game_date"] < self.as_of]
            b = b.dropna(subset=["athlete_id", "team_id"])
            b["athlete_id"] = b["athlete_id"].astype("int64")
            b["team_id"] = b["team_id"].astype("int64")
            b["minutes"] = pd.to_numeric(b["minutes"], errors="coerce").fillna(0.0)
            b.loc[b["did_not_play"].fillna(False).astype(bool), "minutes"] = 0.0
            self.box = b
        self.roster = self._load_roster(raw)
        self._cache: dict[int, pd.DataFrame] = {}

    def _load_roster(self, raw) -> pd.DataFrame:
        """`team_id, athlete_id, name` for every active rostered player, if published."""
        p = raw / f"rosters_{self.season}.parquet"
        empty = pd.DataFrame(columns=["team_id", "athlete_id", "name"])
        if not p.exists():
            return empty
        try:
            r = pd.read_parquet(p, columns=["team_id", "athlete_id", "display_name",
                                            "status_type"])
        except Exception:                             # noqa: BLE001 - schema drift
            return empty
        r = r[r["status_type"].fillna("active").astype(str).str.lower() != "inactive"]
        r = r.dropna(subset=["team_id", "athlete_id"])
        return pd.DataFrame({"team_id": r["team_id"].astype("int64"),
                             "athlete_id": r["athlete_id"].astype("int64"),
                             "name": r["display_name"].astype(str)})

    def table(self, team_id: int) -> pd.DataFrame:
        """One row per player: `mpg`, `played_last`, `min_share`, `games_in_window`.

        `mpg` is season minutes / **appearances** (games with minutes > 0), which
        is what "season mpg" means on every box-score page. `min_share` is the
        trailing-window share `foresight` defines (see the module docstring).
        """
        tid = int(team_id)
        if tid in self._cache:
            return self._cache[tid]
        b = self.box[self.box["team_id"] == tid]
        cols = ["athlete_id", "name", "mpg", "played_last", "min_share",
                "games_in_window", "season_minutes"]
        ros = self.roster[self.roster["team_id"] == tid]
        if b.empty:
            out = pd.DataFrame({"athlete_id": ros["athlete_id"], "name": ros["name"],
                                "mpg": 0.0, "played_last": False, "min_share": 0.0,
                                "games_in_window": 0, "season_minutes": 0.0},
                               columns=cols).reset_index(drop=True)
            self._cache[tid] = out
            return out
        dates = np.sort(b["game_date"].unique())
        window = set(dates[-WINDOW_GAMES:])
        last_date = dates[-1]
        w = b[b["game_date"].isin(window)]
        team_window_minutes = float(w["minutes"].sum())
        played = b[b["minutes"] > 0]
        agg = b.groupby("athlete_id").agg(
            name=("athlete_display_name", "last"),
            season_minutes=("minutes", "sum"))
        apps = played.groupby("athlete_id")["minutes"].size()
        agg["apps"] = apps.reindex(agg.index).fillna(0)
        agg["mpg"] = agg["season_minutes"] / agg["apps"].clip(lower=1)
        agg.loc[agg["apps"] == 0, "mpg"] = 0.0
        last = b[(b["game_date"] == last_date) & (b["minutes"] > 0)]
        agg["played_last"] = agg.index.isin(set(last["athlete_id"]))
        wm = w[w["minutes"] > 0].groupby("athlete_id")["minutes"]
        agg["win_minutes"] = wm.sum().reindex(agg.index).fillna(0.0)
        agg["games_in_window"] = wm.size().reindex(agg.index).fillna(0).astype(int)
        agg["min_share"] = (agg["win_minutes"] / team_window_minutes
                            if team_window_minutes > 0 else 0.0)
        out = agg.reset_index()[cols]
        # rostered players who have not dressed yet still belong on the list
        extra = ros[~ros["athlete_id"].isin(set(out["athlete_id"]))]
        if len(extra):
            out = pd.concat([out, pd.DataFrame(
                {"athlete_id": extra["athlete_id"].to_numpy(),
                 "name": extra["name"].to_numpy(), "mpg": 0.0, "played_last": False,
                 "min_share": 0.0, "games_in_window": 0, "season_minutes": 0.0})],
                ignore_index=True)
        out = out.sort_values("mpg", ascending=False, ignore_index=True)
        self._cache[tid] = out
        return out

    def lookup(self, team_id: int, player: str) -> pd.Series | None:
        """Resolve a report's player name against that team's box rows."""
        t = self.table(team_id)
        if t.empty:
            return None
        want = name_keys(player)
        if not want:
            return None
        best, best_rank = None, 99
        for row in t.itertuples():
            keys = name_keys(row.name)
            if not (keys & want):
                continue
            # a full-name hit beats a surname-only hit
            rank = 0 if _fold(player) in keys else 1
            if rank < best_rank:
                best, best_rank = row, rank
        if best is None:
            return None
        return t.loc[best.Index]


# ---------------------------------------------------------------- impact

def build_player_impact(seasons=(2024, 2025, 2026, 2027), min_mpg: float = 10.0,
                        verbose: bool = True) -> pd.DataFrame:
    """Trim cbb-rapm's `ratings_box.parquet` into the committed snapshot.

    Latest `asof` row per `(season, athlete_id)`, players above `min_mpg`, five
    columns plus provenance. Read-only against the model stack; the output is a
    few hundred kB, which is what makes it commit-friendly.
    """
    src = config.cbb_rapm_path() / "data" / "mbb" / "exp" / "ratings_box.parquet"
    if not src.exists():
        raise FileNotFoundError(
            f"{src} not found - build it in cbb-rapm "
            "(cd src && python3 -m hoops.exp.players_box ratings)")
    r = pd.read_parquet(src, columns=["athlete_id", "name", "season", "asof",
                                      "team_id", "net_impact", "mpg"])
    r = r[r["season"].isin(list(seasons))]
    r = r.sort_values("asof").drop_duplicates(["season", "athlete_id"], keep="last")
    r = r[r["mpg"] > float(min_mpg)]
    out = r[["athlete_id", "name", "team_id", "season", "net_impact", "mpg", "asof"]] \
        .sort_values(["season", "net_impact"], ascending=[True, False]) \
        .reset_index(drop=True)
    config.PKG_DATA.mkdir(parents=True, exist_ok=True)
    out.to_parquet(config.PLAYER_IMPACT_PATH, index=False, compression="zstd")
    if verbose:
        kb = config.PLAYER_IMPACT_PATH.stat().st_size / 1024
        print(f"[availability] wrote {config.PLAYER_IMPACT_PATH} "
              f"({len(out)} rows, {kb:.0f} kB, asof<= {out['asof'].max().date()})")
    return out


class Impact:
    """The player-impact snapshot, with a per-season replacement level."""

    def __init__(self, season: int):
        self.season = int(season)
        p = config.PLAYER_IMPACT_PATH
        if not p.exists():
            self.by_athlete: dict[int, float] = {}
            self.replacement = 0.0
            self.asof = None
            return
        df = pd.read_parquet(p)
        cur = df[df["season"] == self.season]
        src = cur if len(cur) else df[df["season"] == df["season"].max()]
        # a player with no current-season rating falls back to his most recent one
        prior = df[df["season"] < self.season].sort_values("season")
        self.by_athlete = {int(a): float(v) for a, v in
                           zip(prior["athlete_id"], prior["net_impact"])}
        self.by_athlete.update({int(a): float(v) for a, v in
                                zip(src["athlete_id"], src["net_impact"])})
        self.replacement = float(np.percentile(src["net_impact"], REPLACEMENT_PCT)) \
            if len(src) else 0.0
        self.asof = pd.Timestamp(src["asof"].max()) if len(src) else None

    def net(self, athlete_id: int | None) -> float:
        """A player's per-slot net impact; league average (0.0) when unrated."""
        if athlete_id is None:
            return 0.0
        return self.by_athlete.get(int(athlete_id), 0.0)

    def team_delta(self, absences: list[Absence]) -> float:
        """Points of that team's margin lost to its out rotation players."""
        loss = sum(a.min_share * (self.replacement - a.net_impact)
                   for a in absences if a.rotation)
        return SLOTS * (PACE / 100.0) * loss


# ---------------------------------------------------------------- the seam

#: major conferences get searched first when the slate exceeds `max_games`
MAJOR_CONFERENCES = frozenset({"acc", "atlantic coast", "big east", "big ten",
                               "big 10", "big twelve", "big 12", "sec",
                               "southeastern"})


def _is_major(conf) -> bool:
    return str(conf or "").strip().lower() in MAJOR_CONFERENCES


def desk_candidates(games, ts: TeamSeason) -> list[dict]:
    """The injury desk's input shape, in the order it should spend its budget.

    One dict per game with both sides' **full** active roster, each player
    carrying `mpg` and `played_last_game`. Ordered major-conference games first,
    then smallest `|spread|` - the desk checks at most `max_games` of whatever it
    is handed, in order, so this ordering is what actually decides which games
    get a human-grade look.
    """
    out = []
    for g in games:
        entry = {"game_id": int(g.game_id), "tip_et": g.tip_et}
        for side in ("home", "away"):
            team = g.home if side == "home" else g.away
            tid = int(team["team_id"])
            tbl = ts.table(tid)
            entry[side] = {
                "team_id": tid,
                "name": team.get("name"),
                "conference": team.get("conf"),
                "roster": [{"player": str(r["name"]), "mpg": round(float(r["mpg"]), 1),
                            "played_last_game": bool(r["played_last"])}
                           for r in tbl.to_dict("records")],
            }
        entry["_major"] = _is_major(entry["home"]["conference"]) \
            or _is_major(entry["away"]["conference"])
        entry["_spread"] = abs(float(g.line_home)) if g.line_home is not None else 99.0
        out.append(entry)
    out.sort(key=lambda e: (0 if e["_major"] else 1, e["_spread"]))
    for e in out:
        e.pop("_major", None)
        e.pop("_spread", None)
    return out


def fetch_reports(games, day: date, season_box: TeamSeason | None = None,
                  verbose: bool = True):
    """Call `pipeline.injuries.fetch_injury_reports`; None on anything going wrong.

    The seam is deliberately narrow and deliberately forgiving: a missing module,
    a bad signature, an exception or a `None` all mean the same thing to this
    pipeline - run rule 2 alone and label the day `proxy_only`.
    """
    try:
        from .injuries import fetch_injury_reports    # noqa: PLC0415
    except Exception as e:                            # noqa: BLE001
        if verbose:
            print(f"[availability] no injury module ({e.__class__.__name__}); proxy only")
        return None
    ts = TeamSeason(config.season_of(day), day) if season_box is None else season_box
    payload = desk_candidates(games, ts)
    try:
        out = fetch_injury_reports(payload, date_et=day.isoformat())
    except TypeError:                                 # an older/narrower signature
        try:
            out = fetch_injury_reports(payload)
        except Exception as e:                        # noqa: BLE001
            print(f"[availability] injury reports failed ({e.__class__.__name__}: {e}); "
                  "degrading to proxy only")
            return None
    except Exception as e:                            # noqa: BLE001
        print(f"[availability] injury reports failed ({e.__class__.__name__}: {e}); "
              "degrading to proxy only")
        return None
    if out is None:
        if verbose:
            print("[availability] injury reports unavailable; degrading to proxy only")
        return None
    if verbose:
        n = sum(len(e.get("reports") or []) for e in out if isinstance(e, dict))
        print(f"[availability] injury desk covered {len(out)}/{len(payload)} games, "
              f"{n} player reports")
    return out


def index_reports(reports) -> dict[int, list[dict]]:
    """`{game_id -> [report, ...]}` from the contract's injuries payload.

    A game present with an **empty** `reports` array means "searched, found
    nothing" and still appears in the index (as an empty list), which is how
    `checked_games` can tell it apart from a game the desk never reached.
    """
    if not reports:
        return {}
    if isinstance(reports, dict):
        reports = [reports] if "reports" in reports else list(reports.get("games") or [])
    idx: dict[int, list[dict]] = {}
    for entry in reports:
        if not isinstance(entry, dict):
            continue
        try:
            gid = int(entry["game_id"])
        except (KeyError, TypeError, ValueError):
            continue
        idx.setdefault(gid, []).extend(list(entry.get("reports") or []))
    return idx


# ---------------------------------------------------------------- the rules

def _absence(team: str, team_id: int, row, source: str, note: str) -> Absence:
    return Absence(team=team, team_id=int(team_id),
                   athlete_id=None if row is None else int(row["athlete_id"]),
                   player="unknown" if row is None else str(row["name"]),
                   mpg=0.0 if row is None else float(row["mpg"]),
                   min_share=0.0 if row is None else float(row["min_share"]),
                   net_impact=0.0,
                   source=source, note=note,
                   rotation=bool(row is not None
                                 and row["min_share"] >= ROTATION_MIN_SHARE
                                 and row["games_in_window"] >= ROTATION_MIN_GAMES))


def team_absences(team: str, team_id: int, ts: TeamSeason,
                  reports: list[dict] | None) -> tuple[list[Absence], bool]:
    """Apply rules 1 and 2 to one team. Returns `(absences, had_report)`.

    Rule 1 runs over whatever the injury module said about this team; rule 2 then
    runs over **every other** player on the team, which is what makes the two
    rules composable: a reported `probable` is AVAILABLE and is not re-examined
    by rule 2, while a player nobody mentioned is still caught by rule 2 if he is
    a 20-minute man who missed the last game.
    """
    table = ts.table(team_id)
    out: list[Absence] = []
    covered: set[int] = set()
    had_report = False

    for rep in (reports or []):
        if int(rep.get("team_id", -1)) != int(team_id):
            continue
        status = str(rep.get("status") or "no_report").strip().lower()
        player = str(rep.get("player") or "").strip()
        note = str(rep.get("note") or "").strip()
        row = ts.lookup(team_id, player)
        if status == "no_report" or status not in (
                STATUS_OUT + STATUS_IN + STATUS_Q):
            # "no information" - and an unrecognised status is treated the same
            # way - so the player stays uncovered and rule 2 still judges him
            continue
        if row is not None:
            covered.add(int(row["athlete_id"]))
        had_report = True
        if status in STATUS_IN:
            continue                                   # rule 1: AVAILABLE
        if status in STATUS_OUT:
            out.append(_absence(team, team_id, row, "report",
                                note or f"{status} (injury report)"))
            continue
        if status in STATUS_Q:
            # rule 1: questionable -> OUT iff he did NOT play the previous game
            if row is None or not bool(row["played_last"]):
                out.append(_absence(team, team_id, row, "report",
                                    note or "questionable, did not play the "
                                            "previous game"))
            continue

    if not table.empty:
        for row in table.to_dict("records"):
            if int(row["athlete_id"]) in covered:
                continue
            # rule 2: OUT iff season mpg > 20 AND did not play the previous game
            if row["mpg"] > PROXY_MPG and not bool(row["played_last"]):
                out.append(_absence(team, team_id, row, "proxy",
                                    f"no report; {row['mpg']:.1f} mpg and did not "
                                    "play the team's previous game"))
    return out, had_report


def evaluate(games, day: date | None = None, reports=None, season_box=None,
             verbose: bool = True) -> dict[int, GameAvailability]:
    """Availability for every game in `games`; `{game_id -> GameAvailability}`.

    A game the desk never reached (absent from `reports`) is scored under rule 2
    alone, exactly like a game it reached and found nothing about - the
    difference is recorded in `checked`, not in the arithmetic.
    """
    day = config.parse_date(day)
    season = config.season_of(day)
    ts = TeamSeason(season, day) if season_box is None else season_box
    imp = Impact(season)
    idx = index_reports(reports)
    out: dict[int, GameAvailability] = {}
    for g in games:
        gid = int(g.game_id)
        rep = idx.get(gid)
        ga = GameAvailability(game_id=gid, checked=gid in idx)
        for side, team in (("home", g.home), ("away", g.away)):
            abs_, had = team_absences(side, int(team["team_id"]), ts, rep)
            for a in abs_:
                a.net_impact = imp.net(a.athlete_id)
            ga.absences.extend(abs_)
            if had:
                ga.mode = "report"
            share = sum(a.min_share for a in abs_ if a.rotation)
            if side == "home":
                ga.abs_share_home = share
            else:
                ga.abs_share_away = share
        home_abs = [a for a in ga.absences if a.team == "home"]
        away_abs = [a for a in ga.absences if a.team == "away"]
        ga.player_delta = imp.team_delta(home_abs) - imp.team_delta(away_abs)
        out[gid] = ga
    if verbose:
        n_abs = sum(len(v.absences) for v in out.values())
        n_gate = sum(1 for v in out.values() if abs(v.term) >= GATE_MIN)
        n_chk = sum(1 for v in out.values() if v.checked)
        print(f"[availability] {len(out)} games ({n_chk} report-checked), "
              f"{n_abs} players out, {n_gate} clear the {GATE_MIN}-point gate "
              f"(impact snapshot asof {imp.asof.date() if imp.asof else 'missing'})")
    return out


def main() -> None:                                   # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline.availability")
    ap.add_argument("cmd", choices=["impact", "show"])
    ap.add_argument("--date")
    a = ap.parse_args()
    if a.cmd == "impact":
        build_player_impact()
        return
    from . import slate
    s = slate.build(a.date)
    av = evaluate(s["candidates"], s["date"])
    for g in s["candidates"]:
        v = av[g.game_id]
        print(f"  {g.away['name']:>20} @ {g.home['name']:<20} "
              f"net_share {v.net_abs_share:+.3f} pdelta {v.player_delta:+6.2f} "
              f"term {v.term:+5.2f}")
        for x in v.absences:
            print(f"      [{x.team}] {x.player} {x.mpg:.1f} mpg "
                  f"share {x.min_share:.3f} net {x.net_impact:+.2f} ({x.source})")


if __name__ == "__main__":                            # pragma: no cover
    main()
