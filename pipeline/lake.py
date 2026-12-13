"""The mini data lake and a leak-safe `Store` over it.

The core-3 models are the bake-off models **unchanged** - they are imported from
`hoops.exp.models.{bayes,effridge,elo}` and read their inputs through
`hoops.exp.store.Store`. So the production job is not to reimplement them, it is
to hand them a lake they recognise.

That lake is `$MODEL_EDGE_DATA/raw/`, in exactly the layout
`hoops.exp.games`/`Store` expect, assembled from two places:

**Downloaded** (`hoops.fetch`'s sportsdataverse releases, public, no key) for
`FIT_SEASONS` - `schedule_<s>`, `team_box_<s>`, `player_box_<s>`, the optional
`rosters_<s>`, and the derived `teams_<s>` (the D1 reference set). `pbp_<s>` is
**not** fetched: it is 40-90 MB a season and no core-3 model reads it.

**Overlaid** from the model stack's own lake when that checkout has one -
`crosswalk/`, `recruiting/`, `cbbd/`, `espn_api/`, `torvik/`, `ratings/`,
`lines/`, symlinked read-only into the mini lake. These carry the preseason feed
(On3/247 recruiting, the transfer portal, preseason AP) and Torvik's
end-of-season ratings, which the models' season-to-season priors use. The
overlay is a **fidelity upgrade, not a requirement**: without it
`Store.preseason()` still returns its 15 stable columns with the recruiting /
portal / AP ones NaN, `torvik_prev` raises and the models' own `try/except`
paths fall back, and `bayes`'s conference layer collapses to a single pooled
conference. `lake_status()` reports which mode a run used and the day JSON
records it. Set `MODEL_EDGE_NO_OVERLAY=1` to force the standalone path.

The game table is built by `hoops.exp.games.build` over `FIT_SEASONS` and cached
to `$MODEL_EDGE_DATA/exp/games.parquet`. Its `spread_close` column is mostly
empty in a standalone lake and that is fine: **no core-3 model reads the market**
(they never call `store.market`), and today's price comes from The Odds API.

Today's not-yet-played games are *not* in the table - it is built from completed
games only - so `Store.games_before(today)` is exactly the right training feed
and the models' as-of discipline carries over unchanged.
"""
from __future__ import annotations

import os
import shutil
from datetime import date
from pathlib import Path

import pandas as pd

from . import config

#: sportsdataverse extracts the core-3 need. `pbp` is deliberately absent.
KINDS = ("schedule", "team_box", "player_box")
OPTIONAL_KINDS = ("rosters",)

#: subdirectories of the model stack's lake that upgrade the preseason feed
OVERLAY_DIRS = ("crosswalk", "recruiting", "cbbd", "espn_api", "torvik",
                "ratings", "lines")

#: a zero-row crosswalk keeps `hoops.exp.games.load_crosswalk` happy when the
#: model stack has no lake: every `team_map` is then empty, which only means the
#: (unused) line joins find nothing.
_CROSSWALK_COLS = ["source", "source_id", "source_name", "espn_team_id",
                   "season_first", "season_last", "match_method", "confidence"]


# ---------------------------------------------------------------- download

def _fetch_module():
    config.add_model_stack()
    from hoops import fetch           # noqa: PLC0415 - needs sys.path first
    return fetch


def download_season(season: int, refresh: bool = False, verbose: bool = True) -> None:
    """Pull one season's extracts into the mini lake, skipping what is present.

    `refresh` re-pulls the nightly-changing files - which is what the current
    season needs every run, and what a finished season never needs.
    """
    fetch = _fetch_module()
    raw = config.raw_dir()
    for kind in KINDS:
        dest = raw / f"{kind}_{season}.parquet"
        if dest.exists() and not refresh:
            continue
        url = fetch.url_for("mbb", kind, season)
        if verbose:
            print(f"[lake] get {kind}_{season}")
        fetch.download(url, dest)
    for kind in OPTIONAL_KINDS:
        dest = raw / f"{kind}_{season}.parquet"
        if dest.exists() and not refresh:
            continue
        try:
            fetch.download(fetch.url_for("mbb", kind, season), dest)
            if verbose:
                print(f"[lake] get {kind}_{season}")
        except Exception as e:                         # noqa: BLE001
            if verbose:
                print(f"[lake] optional {kind}_{season} unavailable ({e.__class__.__name__})")


def build_teams(season: int, verbose: bool = True) -> None:
    """Derive `teams_<season>.parquet` (the D1 set) the same way `hoops.fetch` does.

    `hoops.fetch.build_teams` reads from *its own* repo root, so the frame is
    rebuilt here against the mini lake instead of calling it directly.
    """
    raw = config.raw_dir()
    dest = raw / f"teams_{season}.parquet"
    sched = pd.read_parquet(raw / f"schedule_{season}.parquet")
    conf_games = sched[sched["conference_competition"].fillna(False).astype(bool)]
    d1_confs = set(conf_games["home_conference_id"].dropna()) | \
        set(conf_games["away_conference_id"].dropna())
    names: dict = {}
    for cid, grp in conf_games.groupby("home_conference_id"):
        for col in ("groups_short_name", "groups_name"):
            if col in grp and grp[col].notna().any():
                names[cid] = grp[col].mode().iloc[0]
                break

    sides = []
    for side in ("home", "away"):
        cols = {f"{side}_id": "team_id", f"{side}_display_name": "display_name",
                f"{side}_short_display_name": "short_name",
                f"{side}_abbreviation": "abbreviation", f"{side}_location": "location",
                f"{side}_name": "mascot", f"{side}_logo": "logo",
                f"{side}_color": "color", f"{side}_alternate_color": "alt_color",
                f"{side}_conference_id": "conference_id"}
        df = sched[[c for c in cols if c in sched.columns]].rename(columns=cols)
        df["date"] = sched["date"]
        sides.append(df)
    t = pd.concat(sides, ignore_index=True)
    t["team_id"] = pd.to_numeric(t["team_id"], errors="coerce")
    t = t.dropna(subset=["team_id"]).astype({"team_id": int}).sort_values("date")

    conf_mode = t.dropna(subset=["conference_id"]).groupby("team_id")["conference_id"] \
                 .agg(lambda s: s.mode().iloc[0])
    last = t.groupby("team_id").last().drop(columns=["conference_id", "date"])
    last["conference_id"] = conf_mode
    d1 = set(conf_mode[conf_mode.isin(d1_confs)].index)
    prev = raw / f"teams_{season - 1}.parquet"
    if prev.exists():
        d1 |= set(pd.read_parquet(prev)["team_id"].astype(int)) & set(last.index)
    out = last.loc[sorted(d1)].reset_index()
    out["conference"] = out["conference_id"].map(names).fillna("")
    out["season"] = season
    out.to_parquet(dest)
    if verbose:
        print(f"[lake] teams_{season}: {len(out)} D1 teams")


# ---------------------------------------------------------------- overlay

def overlay_enabled() -> bool:
    return os.environ.get("MODEL_EDGE_NO_OVERLAY", "").strip() in ("", "0")


def apply_overlay(verbose: bool = True) -> list[str]:
    """Symlink the model stack's auxiliary lake dirs into the mini lake.

    Returns the names actually linked. Read-only: a symlink never writes into
    the source repo, and an existing real directory in the mini lake is left
    alone.
    """
    if not overlay_enabled():
        return []
    src_root = config.cbb_rapm_path() / "data" / "mbb" / "raw"
    raw = config.raw_dir()
    linked = []
    for name in OVERLAY_DIRS:
        src, dst = src_root / name, raw / name
        if not src.is_dir():
            continue
        if dst.is_symlink():
            if dst.resolve() == src.resolve():
                linked.append(name)
                continue
            dst.unlink()
        elif dst.exists():
            continue
        dst.symlink_to(src, target_is_directory=True)
        linked.append(name)
    if verbose and linked:
        print(f"[lake] overlay: {', '.join(linked)}")
    return linked


def _ensure_crosswalk() -> bool:
    """True when a real crosswalk is present; otherwise write the empty stub."""
    p = config.raw_dir() / "crosswalk" / "teams.parquet"
    if p.exists():
        return True
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({c: pd.Series(dtype="object") for c in _CROSSWALK_COLS}) \
      .to_parquet(p, index=False)
    return False


# ---------------------------------------------------------------- assembly

def ensure(seasons=config.FIT_SEASONS, refresh_current: bool = True,
           verbose: bool = True) -> dict:
    """Make the mini lake ready for a fit, and report what it is made of."""
    cur = max(seasons)
    for s in seasons:
        download_season(s, refresh=(refresh_current and s == cur), verbose=verbose)
        build_teams(s, verbose=verbose)
    linked = apply_overlay(verbose=verbose)
    real_cw = _ensure_crosswalk()
    return lake_status(seasons, linked, real_cw)


def lake_status(seasons=config.FIT_SEASONS, linked: list[str] | None = None,
                real_crosswalk: bool | None = None) -> dict:
    raw = config.raw_dir()
    if linked is None:
        linked = [n for n in OVERLAY_DIRS if (raw / n).exists()]
    if real_crosswalk is None:
        p = raw / "crosswalk" / "teams.parquet"
        real_crosswalk = p.exists() and len(pd.read_parquet(p)) > 0
    return {"seasons": list(seasons), "overlay": sorted(linked),
            "mode": "overlay" if real_crosswalk and linked else "standalone",
            "raw_dir": str(raw)}


def games_path() -> Path:
    return config.exp_dir() / "games.parquet"


def build_games(seasons=config.FIT_SEASONS, verbose: bool = True) -> pd.DataFrame:
    """`hoops.exp.games.build` over the mini lake, cached to `exp/games.parquet`."""
    config.add_model_stack()
    from hoops.exp import games as G                   # noqa: PLC0415
    return G.build(tuple(seasons), raw_dir=config.raw_dir(), out=games_path(),
                   verbose=verbose)


def load_games(seasons=config.FIT_SEASONS, rebuild: bool = False,
               verbose: bool = True) -> pd.DataFrame:
    """The cached mini game table, rebuilt when stale relative to the raw lake."""
    p = games_path()
    if rebuild or not p.exists():
        return build_games(seasons, verbose=verbose)
    raw = config.raw_dir()
    newest = max((f.stat().st_mtime for f in raw.glob("schedule_*.parquet")), default=0)
    if newest > p.stat().st_mtime:
        if verbose:
            print("[lake] game table is older than the schedule files; rebuilding")
        return build_games(seasons, verbose=verbose)
    return pd.read_parquet(p)


def store(as_of: date, games: pd.DataFrame | None = None, seasons=config.FIT_SEASONS,
          verbose: bool = True):
    """A `hoops.exp.store.Store` clocked at `as_of`, reading the mini lake.

    `as_of` is the production equivalent of a harness window start: every accessor
    serves rows **strictly before** it and refuses anything later, so a model
    fitted here sees exactly what it would have seen in the bake-off.
    """
    config.add_model_stack()
    from hoops.exp.store import Store                  # noqa: PLC0415
    g = load_games(seasons, verbose=verbose) if games is None else games
    return Store(g, raw_dir=config.raw_dir(), now=pd.Timestamp(as_of),
                 season=config.season_of(as_of))


def clear() -> None:                                  # pragma: no cover - maintenance
    """Delete the mini lake (not the HTTP cache)."""
    for d in (config.raw_dir(), config.exp_dir()):
        shutil.rmtree(d, ignore_errors=True)


def main() -> None:                                   # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline.lake")
    ap.add_argument("cmd", choices=["ensure", "games", "status", "clear"])
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    if a.cmd == "clear":
        clear()
        print("[lake] cleared")
        return
    if a.cmd == "status":
        print(lake_status())
        return
    st = ensure(refresh_current=a.refresh)
    print(f"[lake] {st}")
    if a.cmd == "games":
        g = load_games(rebuild=a.refresh)
        print(f"[lake] {len(g)} games, seasons {sorted(set(g['season']))}")


if __name__ == "__main__":                             # pragma: no cover
    main()
