"""The nightly orchestrator.

    python -m pipeline.run_nightly [--date YYYY-MM-DD] [--proxy-only] [--skip-grade]

Order of operations, and what each step is allowed to do to the exit code:

1. **grade yesterday** - previous ET day's file x ESPN finals -> `ledger.json`.
   Soft: a grading failure is logged and the night continues (`--skip-grade`
   skips it outright).
2. **slate** - ESPN scoreboard x The Odds API. **Hard**: no slate, no night.
   Exit 2.
3. **lake** - download/refresh the sportsdataverse extracts and rebuild the mini
   game table if the schedule moved. Hard: without it there is no core-3.
   Exit 3.
4. **availability** - `pipeline.injuries` via the narrow seam, then the contract's
   rules. Soft: a failure here degrades the night to `injury_mode =
   "proxy_only"`, which is recorded in the day file. `--proxy-only` forces that
   path without calling the module at all.
5. **models** - the core-3, fitted as of the date, over the candidates. Hard if
   every model fails. Exit 4.
6. **bets** - the precommitted rule, then `site/data/days/<date>.json` and
   `site/data/index.json`.

So: **exit 0 even on a night with no bets** (that is the normal case), nonzero
only on a hard failure.
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from datetime import timedelta

import pandas as pd

from . import availability, bets, config, lake, models, slate

EXIT_OK = 0
EXIT_NO_SLATE = 2
EXIT_NO_LAKE = 3
EXIT_NO_MODELS = 4


def run(day=None, proxy_only: bool = False, skip_grade: bool = False,
        refresh_odds: bool = False, verbose: bool = True) -> int:
    t0 = time.time()
    day = config.parse_date(day)
    print(f"[nightly] {day.isoformat()} (ET)  proxy_only={proxy_only}")

    # 1 ------------------------------------------------------------- grading
    if not skip_grade:
        try:
            bets.grade(day - timedelta(days=1), verbose=verbose)
        except Exception as e:                           # noqa: BLE001
            print(f"[nightly] grading failed ({e.__class__.__name__}: {e}); continuing")

    # 2 --------------------------------------------------------------- slate
    try:
        s = slate.build(day, refresh_odds=refresh_odds, verbose=verbose)
    except slate.NoSlate as e:
        print(f"[nightly] HARD FAILURE: {e}")
        return EXIT_NO_SLATE
    except Exception as e:                               # noqa: BLE001
        traceback.print_exc()
        print(f"[nightly] HARD FAILURE building the slate: {e.__class__.__name__}")
        return EXIT_NO_SLATE

    # 3 ---------------------------------------------------------------- lake
    try:
        lake_st = lake.ensure(verbose=verbose)
        games = lake.load_games(verbose=verbose)
    except Exception as e:                               # noqa: BLE001
        traceback.print_exc()
        print(f"[nightly] HARD FAILURE preparing the data lake: {e.__class__.__name__}")
        return EXIT_NO_LAKE

    cands = s["candidates"]

    # 4 -------------------------------------------------------- availability
    reports = None
    injury_mode = "proxy_only"
    season_box = availability.TeamSeason(config.season_of(day), day)
    if not proxy_only and cands:
        reports = availability.fetch_reports(cands, day, season_box=season_box,
                                             verbose=verbose)
        if reports is not None:
            injury_mode = "sonnet"
    try:
        avail = availability.evaluate(cands, day, reports=reports,
                                      season_box=season_box, verbose=verbose)
    except Exception as e:                               # noqa: BLE001
        traceback.print_exc()
        print(f"[nightly] availability failed ({e.__class__.__name__}); "
              "no adjustment, no bets can clear the gate")
        avail = {int(g.game_id): availability.GameAvailability(int(g.game_id))
                 for g in cands}
        injury_mode = "proxy_only"

    # 5 -------------------------------------------------------------- models
    frame = models.pregame_frame(cands, day)
    if len(frame):
        store = lake.store(day, games=games, verbose=verbose)
        preds = models.predict(frame, day=day, store=store, verbose=verbose)
        if int(preds["n_models"].max() or 0) == 0:
            print("[nightly] HARD FAILURE: no core-3 model priced any game")
            return EXIT_NO_MODELS
    else:
        # a lined-but-empty candidate list is a normal quiet night, not a failure
        preds = pd.DataFrame(columns=["game_id", *models.MODELS,
                                      "n_models", "mean_margin"])

    # 6 ---------------------------------------------------------------- bets
    picks, near, counts = bets.select(cands, preds, avail)
    meta = {
        "slate": {"pre_tip": sum(1 for g in s["games"] if not g.tipped),
                  "lined": sum(1 for g in s["games"] if g.lined),
                  "odds": s["odds"]},
        "lake": lake_st,
        "models": {"fit_seasons": list(config.FIT_SEASONS),
                   "train_games": int(len(games)),
                   "priced": int(preds["n_models"].gt(0).sum()) if len(preds) else 0,
                   "timings_s": {k: round(v, 1) for k, v in
                                 (preds.attrs.get("timings") or {}).items()}},
        "availability": {
            "report_checked": sorted(gid for gid, v in avail.items() if v.checked),
            "players_out": sum(len(v.absences) for v in avail.values()),
            "gate_cleared": sum(1 for v in avail.values()
                                if abs(v.term) >= availability.GATE_MIN)},
        "selection": counts,
        "quota": s["quota"],
        "runtime_s": None,
    }
    meta["runtime_s"] = round(time.time() - t0, 1)
    bets.write_day(day, picks, near, s["slate_size"], len(cands), injury_mode,
                   extra=meta, verbose=verbose)
    bets.write_index(verbose=verbose)
    print(f"[nightly] done in {meta['runtime_s']}s: slate {s['slate_size']}, "
          f"candidates {len(cands)}, bets {len(picks)}, near misses {len(near)}, "
          f"injury_mode {injury_mode}")
    return EXIT_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline.run_nightly", description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="ET date, YYYY-MM-DD (default: today ET)")
    ap.add_argument("--proxy-only", action="store_true",
                    help="skip pipeline.injuries entirely; rule 2 alone")
    ap.add_argument("--skip-grade", action="store_true",
                    help="do not grade the previous day")
    ap.add_argument("--refresh-odds", action="store_true",
                    help="force a live Odds API call (costs 1 credit)")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)
    return run(a.date, proxy_only=a.proxy_only, skip_grade=a.skip_grade,
               refresh_odds=a.refresh_odds, verbose=not a.quiet)


if __name__ == "__main__":
    sys.exit(main())
