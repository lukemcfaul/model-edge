"""The live core-3: `bayes`, `effridge`, `elo`, production-fit as of today.

These are **the bake-off models, imported not reimplemented** -
`hoops.exp.models.bayes`, `.effridge`, `.elo`, with their tuned `HP`/`P`/`PARAMS`
untouched. The only thing production changes is the clock and the frame:

* the clock is **today**, not a Monday window start. `lake.store(day)` builds a
  `hoops.exp.store.Store` with `now = today`, so every accessor still serves rows
  *strictly before* today and still raises `AsOfError` past it - the harness's
  leakage rules hold verbatim, with a tighter clock than the bake-off's (the
  harness predicts a whole week from its Monday; we predict tonight from this
  morning, which is strictly more information and exactly what a live run has).
* the frame is today's slate rendered in `hoops.exp.games.PREGAME_COLS`:
  `game_id, date, season, home_id, away_id, neutral, conf_game, rest_home,
  rest_away`. `rest_*` is rebuilt here with `games.py`'s own semantics - days
  since that team's previous **completed** game of the season from *every* game
  including guarantee games, capped at 10, NaN on a team's first game.

Each model is instantiated once, `fit`-ted at the season it is predicting and
asked for one frame. The *early-season* question - a team with three games
played - needs no special handling here and gets none: it is the whole point of
each model's preseason prior (bayes shrinks to a learned transition regression
with `k_att = 8` pseudo-games, effridge anchors its ridge at
`prior_games = 6` games of prior, elo resets to its anchor regression and widens
`K` by `1 + 1.6 e^(-gp/6)`). Production inherits that behaviour unchanged.

A model may legitimately decline a game - a team that has never appeared in the
fit window has no rating - so `predict` returns one row per game it could price
and `mean_margin` is the mean of **whichever** of the three answered. Games no
model priced are dropped from the candidate list with a recorded reason.

Runtime, warm (lake present, game table cached): ~60-90 s, dominated by `elo`'s
sequential walk over the whole table and `bayes`'s per-season "true talent" fits.
"""
from __future__ import annotations

import time
from datetime import date

import numpy as np
import pandas as pd

from . import config, lake

MODELS = ("bayes", "effridge", "elo")

#: `hoops.exp.games.PREGAME_COLS`, restated so a test can assert the contract
PREGAME_COLS = ("game_id", "date", "season", "home_id", "away_id",
                "neutral", "conf_game", "rest_home", "rest_away")

MAX_REST = 10.0


# ---------------------------------------------------------------- the frame

def rest_days(day: date, team_ids, season: int | None = None) -> dict[int, float]:
    """`{team_id -> days since its previous completed game}`, capped at 10.

    Read from the mini lake's `schedule_<season>.parquet` so guarantee games
    against non-D1 opponents count, exactly as `hoops.exp.games._rest` does.
    NaN (absent from the mapping) for a team with no earlier game this season.
    """
    season = config.season_of(day) if season is None else int(season)
    p = config.raw_dir() / f"schedule_{season}.parquet"
    if not p.exists():
        return {}
    cols = ["game_date", "home_id", "away_id", "status_type_completed"]
    s = pd.read_parquet(p, columns=cols)
    s = s[s["status_type_completed"].fillna(False).astype(bool)]
    s["game_date"] = pd.to_datetime(s["game_date"]).dt.normalize()
    s = s[s["game_date"] < pd.Timestamp(day)]
    long = pd.concat([s[["game_date", "home_id"]].rename(columns={"home_id": "team_id"}),
                      s[["game_date", "away_id"]].rename(columns={"away_id": "team_id"})],
                     ignore_index=True).dropna(subset=["team_id"])
    long["team_id"] = long["team_id"].astype("int64")
    last = long.groupby("team_id")["game_date"].max()
    want = {int(t) for t in team_ids}
    gap = (pd.Timestamp(day) - last.reindex(sorted(want))).dt.days.astype("float64")
    gap = gap.clip(upper=MAX_REST)
    return {int(t): float(v) for t, v in gap.items() if np.isfinite(v)}


def pregame_frame(games, day: date) -> pd.DataFrame:
    """Today's `slate.Game`s as a `PREGAME_COLS` frame the models can read."""
    day_ts = pd.Timestamp(day)
    season = config.season_of(day)
    ids = {g.home["team_id"] for g in games} | {g.away["team_id"] for g in games}
    rest = rest_days(day, ids, season)
    rows = [{"game_id": int(g.game_id), "date": day_ts,
             "season": int(g.season or season),
             "home_id": int(g.home["team_id"]), "away_id": int(g.away["team_id"]),
             "neutral": bool(g.neutral), "conf_game": bool(g.conf_game),
             "rest_home": rest.get(int(g.home["team_id"]), np.nan),
             "rest_away": rest.get(int(g.away["team_id"]), np.nan)}
            for g in games]
    return pd.DataFrame(rows, columns=list(PREGAME_COLS))


# ---------------------------------------------------------------- the fit

def _load(name: str):
    config.add_model_stack()
    import importlib                                    # noqa: PLC0415
    mod = importlib.import_module(f"hoops.exp.models.{name}")
    cls = getattr(mod, "Model", None)
    if cls is None:
        return mod, None
    return mod, cls()


def predict(frame: pd.DataFrame, day: date | None = None, store=None,
            models=MODELS, verbose: bool = True) -> pd.DataFrame:
    """Fit the core-3 as of `day` and price every game in `frame`.

    Returns one row per game with a column per model (home margin, points) plus
    `mean_margin` and `n_models`. Games no model priced are present with NaN.
    """
    day = config.parse_date(day)
    if store is None:
        store = lake.store(day, verbose=verbose)
    season = int(frame["season"].iloc[0]) if len(frame) else config.season_of(day)
    out = pd.DataFrame({"game_id": frame["game_id"].astype("int64")})
    timings: dict[str, float] = {}
    for name in models:
        t0 = time.time()
        try:
            _mod, obj = _load(name)
            if obj is not None and getattr(obj, "fit", None) is not None:
                store.set_now(pd.Timestamp(day), season)
                obj.fit(store)
            store.set_now(pd.Timestamp(day), season)
            got = obj.predict(store, frame) if obj is not None \
                else _mod.predict(store, frame)
            if got is None or not len(got):
                raise ValueError("model declined the whole frame")
            got = pd.DataFrame(got)
            margin = got["pred_home"].astype(float) - got["pred_away"].astype(float)
            col = pd.DataFrame({"game_id": got["game_id"].astype("int64"),
                                name: margin.to_numpy()})
            out = out.merge(col.drop_duplicates("game_id"), on="game_id", how="left")
        except Exception as e:                           # noqa: BLE001
            out[name] = np.nan
            print(f"[models] {name} failed: {e.__class__.__name__}: {e}")
        timings[name] = time.time() - t0
        if verbose:
            n = int(out[name].notna().sum()) if name in out else 0
            print(f"[models] {name}: {n}/{len(frame)} priced ({timings[name]:.0f}s)")
    have = [m for m in models if m in out.columns]
    out["n_models"] = out[have].notna().sum(axis=1)
    out["mean_margin"] = out[have].mean(axis=1, skipna=True)
    out.attrs["timings"] = timings
    return out


def run(games, day: date | None = None, verbose: bool = True) -> pd.DataFrame:
    """`pregame_frame` + `predict` in one call, for the orchestrator."""
    day = config.parse_date(day)
    frame = pregame_frame(games, day)
    if frame.empty:
        return pd.DataFrame(columns=["game_id", *MODELS, "n_models", "mean_margin"])
    return predict(frame, day=day, verbose=verbose)


def main() -> None:                                      # pragma: no cover
    import argparse
    from . import slate
    ap = argparse.ArgumentParser(prog="pipeline.models")
    ap.add_argument("--date")
    a = ap.parse_args()
    s = slate.build(a.date)
    t0 = time.time()
    preds = run(s["candidates"], s["date"])
    byid = {g.game_id: g for g in s["candidates"]}
    for r in preds.itertuples():
        g = byid[r.game_id]
        print(f"  {g.away['name']:>20} @ {g.home['name']:<20} line {g.line_home:+5.1f} "
              f"| bayes {r.bayes:+6.2f} effridge {r.effridge:+6.2f} elo {r.elo:+6.2f} "
              f"| mean {r.mean_margin:+6.2f}")
    print(f"[models] {len(preds)} games in {time.time() - t0:.0f}s")


if __name__ == "__main__":                               # pragma: no cover
    main()
