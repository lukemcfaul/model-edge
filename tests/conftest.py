"""Shared fixtures. Everything here is synthetic - no network, no data lake.

Two redirects keep the suite away from the real artefacts:
`MODEL_EDGE_DATA` points the mini lake and the HTTP cache at a tmp dir, and
`MODEL_EDGE_SITE` points the contract's JSON at another, so a test can write a
day file and a ledger without touching `site/`.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline import availability, config, slate                  # noqa: E402

SEASON = 2027
TODAY = date(2026, 12, 12)


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Redirect every path the pipeline writes to into `tmp_path`."""
    monkeypatch.setenv("MODEL_EDGE_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_EDGE_SITE", str(tmp_path / "site"))
    monkeypatch.setenv("MODEL_EDGE_NO_OVERLAY", "1")
    monkeypatch.delenv("THEODDS_API_KEY", raising=False)
    monkeypatch.setattr(config, "PLAYER_IMPACT_PATH", tmp_path / "impact.parquet")
    monkeypatch.setattr(config, "THEODDS_NAMES_PATH", tmp_path / "names.json")
    return tmp_path


# ------------------------------------------------------------------ box scores

def player_box(rows: list[dict], raw: Path, season: int = SEASON) -> Path:
    """Write a synthetic `player_box_<season>.parquet`.

    `rows` are `{game_date, athlete_id, name, team_id, minutes}`; `game_id` and
    `did_not_play` are derived so the caller only states what matters.
    """
    df = pd.DataFrame(rows)
    df["game_date"] = pd.to_datetime(df["game_date"])
    df["game_id"] = df.groupby(["game_date", "team_id"]).ngroup() + 1
    df["did_not_play"] = df["minutes"].fillna(0) <= 0
    df = df.rename(columns={"name": "athlete_display_name"})
    raw.mkdir(parents=True, exist_ok=True)
    p = raw / f"player_box_{season}.parquet"
    df[["game_id", "game_date", "athlete_id", "athlete_display_name", "team_id",
        "minutes", "did_not_play"]].to_parquet(p, index=False)
    return p


def team_days(team_id: int, players: list[tuple[int, str, list[float]]],
              start: str = "2026-11-10") -> list[dict]:
    """One row per (player, game) from per-player minute series of equal length.

    `players` is `[(athlete_id, name, [minutes per game, oldest first]), ...]`.
    Games are spaced three days apart ending the day before `TODAY`.
    """
    n = len(players[0][2])
    dates = pd.date_range(end=pd.Timestamp(TODAY) - pd.Timedelta(days=1),
                          periods=n, freq="3D")
    out = []
    for aid, name, mins in players:
        assert len(mins) == n, "every player needs one entry per team game"
        for d, m in zip(dates, mins):
            out.append({"game_date": d, "athlete_id": aid, "name": name,
                        "team_id": team_id, "minutes": float(m)})
    _ = start
    return out


@pytest.fixture
def box_dir(sandbox):
    return sandbox / "box"


def make_team_season(rows, box_dir, season: int = SEASON,
                     as_of: date = TODAY) -> availability.TeamSeason:
    player_box(rows, box_dir, season)
    return availability.TeamSeason(season, as_of, raw_dir=box_dir)


def impact_snapshot(rows: list[dict], season: int = SEASON) -> None:
    """`[{athlete_id, net_impact}]` -> the committed-snapshot parquet shape."""
    df = pd.DataFrame(rows)
    df["name"] = df.get("name", pd.Series(["p"] * len(df)))
    df["team_id"] = df.get("team_id", pd.Series([1] * len(df)))
    df["season"] = season
    df["mpg"] = 20.0
    df["asof"] = pd.Timestamp("2026-11-15")
    df[["athlete_id", "name", "team_id", "season", "net_impact", "mpg", "asof"]] \
        .to_parquet(config.PLAYER_IMPACT_PATH, index=False)


# ------------------------------------------------------------------ slate stubs

def game(game_id=1, home_id=100, away_id=200, home="Home U", away="Away U",
         line=None, book=None, status="pre", neutral=False, conf_game=False,
         d1=True, tip="2026-12-12T19:00:00-05:00") -> slate.Game:
    """A `slate.Game` with just the fields the rule touches."""
    return slate.Game(
        game_id=game_id, tip_utc="", tip_et=tip, season=SEASON, neutral=neutral,
        conf_game=conf_game, status=status,
        home={"team_id": home_id, "name": home, "conf": "ACC", "rank": None},
        away={"team_id": away_id, "name": away, "conf": "ACC", "rank": None},
        line_home=line, book=book, d1_vs_d1=d1)
