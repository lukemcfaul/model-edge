"""The frame handed to the core-3: `PREGAME_COLS` and the rest-day arithmetic.

The models themselves are cbb-rapm's and are tested there; what belongs here is
the one thing production adds - turning tonight's slate into the exact frame the
bake-off's `predict(store, games)` expects.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from conftest import SEASON, TODAY, game
from pipeline import config, models


def schedule(rows: list[dict]) -> None:
    """A synthetic `schedule_<season>.parquet` in the sandboxed lake."""
    df = pd.DataFrame(rows)
    df["status_type_completed"] = df.get("status_type_completed", True)
    df["game_date"] = pd.to_datetime(df["game_date"])
    df.to_parquet(config.raw_dir() / f"schedule_{SEASON}.parquet", index=False)


def test_pregame_cols_match_the_harness_contract():
    config.add_model_stack()
    from hoops.exp.games import PREGAME_COLS
    assert models.PREGAME_COLS == PREGAME_COLS


def test_pregame_frame_shape_and_flags(sandbox):
    schedule([{"game_date": "2026-12-09", "home_id": 100, "away_id": 200}])
    g = game(game_id=42, home_id=100, away_id=200, line=-3.0, book="x",
             neutral=True, conf_game=True)
    f = models.pregame_frame([g], TODAY)
    assert list(f.columns) == list(models.PREGAME_COLS)
    row = f.iloc[0]
    assert row["game_id"] == 42 and row["season"] == SEASON
    assert row["date"] == pd.Timestamp(TODAY)
    assert bool(row["neutral"]) and bool(row["conf_game"])
    assert row["rest_home"] == pytest.approx(3.0)      # 12-09 -> 12-12
    assert row["rest_away"] == pytest.approx(3.0)


def test_rest_is_capped_at_ten_and_nan_before_a_first_game(sandbox):
    schedule([{"game_date": "2026-10-20", "home_id": 100, "away_id": 200}])
    f = models.pregame_frame(
        [game(home_id=100, away_id=300, line=-1.0, book="x")], TODAY)
    assert f.iloc[0]["rest_home"] == pytest.approx(models.MAX_REST)
    assert np.isnan(f.iloc[0]["rest_away"])            # 300 has never played


def test_rest_counts_non_d1_games_and_ignores_the_future(sandbox):
    """Guarantee games count; a game dated today or later must not."""
    schedule([
        {"game_date": "2026-12-05", "home_id": 100, "away_id": 200},
        {"game_date": "2026-12-11", "home_id": 100, "away_id": 999},   # sub-D1
        {"game_date": "2026-12-12", "home_id": 100, "away_id": 200},   # tonight
        {"game_date": "2026-12-14", "home_id": 100, "away_id": 200},   # later
    ])
    rest = models.rest_days(TODAY, [100], SEASON)
    assert rest[100] == pytest.approx(1.0)


def test_an_unplayed_game_does_not_count_as_rest(sandbox):
    schedule([
        {"game_date": "2026-12-05", "home_id": 100, "away_id": 200,
         "status_type_completed": True},
        {"game_date": "2026-12-11", "home_id": 100, "away_id": 200,
         "status_type_completed": False},
    ])
    assert models.rest_days(TODAY, [100], SEASON)[100] == pytest.approx(7.0)


def test_an_empty_slate_yields_an_empty_frame(sandbox):
    assert models.pregame_frame([], TODAY).empty
