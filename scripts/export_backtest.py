#!/usr/bin/env python3
"""Export the honest walk-forward bet log to site/data/backtest.json.

The Model Edge site publishes one bet at a time going forward. This script
publishes the *history* the betting rule was selected on, so the backtest can be
read and argued with instead of quoted as a single percentage.

What "honest" means here, precisely, and why it is one join rather than one file
---------------------------------------------------------------------------
The strategy study (cbb-rapm `docs/reports/strategy.md`) grades every
(family, half-life, config) combination it searched into
`strategy_bets.parquet` — 81k rows, almost all of them in-sample. The honest
walk-forward path is the subset where the config *and* the half-life were both
chosen on data strictly before the season being graded; that selection lives in
`strategy_selected.parquet`. So the honest ledger is

    strategy_bets  INNER JOIN  strategy_selected[family == "agreement_gate"]
                   ON (family, season, halflife)

which is exactly what `hoops.exp.edges.meta_ledger` does. It yields **466 bets
over eight evaluation seasons (2020-2027)**.

Two traps this script is written around:

* `strategy_bets.cover` is the *game's* cover sign, `sign(actual_m - line_m)`,
  not the bet's result. The bet result is `side * cover` (+1 win, -1 loss,
  0 push). Reading `cover` directly gives 51.7%; the real answer is 61.9%.
* `games.spread_close` is the posted, home-relative number (negative = home
  favored) while the panel's `line_m` is the market's implied home margin. They
  are exact negations of each other. The site's contract field `line_home`
  is `spread_close`.

Everything this reads is read-only. The only thing written is
`site/data/backtest.json`.

Usage
-----
    python3 scripts/export_backtest.py [--cbb-rapm PATH] [--out PATH]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- constants

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_CBB = REPO.parent / "cbb-rapm"
DEFAULT_OUT = REPO / "site" / "data" / "backtest.json"

FAMILY = "agreement_gate"          # the precommitted rule's family
RULE_CONFIG = "adj:cons3:x3:sprd12:agr0.5"
WIN_UNITS = 0.909                  # flat 1u at -110, matching the ledger contract
LOSS_UNITS = -1.0

# the availability gate, swept. 0.5 is the rule that was actually precommitted.
GATES = (0.0, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5)
ARMS = {
    "pooled": range(2015, 2028),   # the whole panel
    "live": range(2024, 2028),     # the single-book era (strategy.md's "live era")
}

# teams_<season>.parquet files that between them cover every id in the ledger;
# this is the repo's own `_team_names()` idiom (players_onoff_eval.py).
NAME_SEASONS = (2027, 2026, 2020, 2015, 2010)


# ------------------------------------------------------------------- helpers

def die(msg: str) -> "NoReturn":  # noqa: F821
    print(f"export_backtest: {msg}", file=sys.stderr)
    raise SystemExit(1)


def spread_str(x: float | None) -> str:
    """Render a point spread the way a book posts it: +3.5, -7, PK."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "PK"
    v = round(float(x), 1)
    if v == 0:
        return "PK"
    body = f"{abs(v):g}"
    return ("+" if v > 0 else "-") + body


def units_for(result: str) -> float:
    return {"win": WIN_UNITS, "loss": LOSS_UNITS}.get(result, 0.0)


def tally(results: list[str]) -> dict:
    w = results.count("win")
    l = results.count("loss")
    p = results.count("push")
    dec = w + l
    units = round(w * WIN_UNITS + l * LOSS_UNITS, 3)
    n = w + l + p
    return {
        "bets": n, "wins": w, "losses": l, "pushes": p,
        "win_pct": round(100 * w / dec, 2) if dec else None,
        "units": units,
        "roi_pct": round(100 * units / n, 2) if n else None,
    }


# ------------------------------------------------------------- the bet log

def load_honest_ledger(exp: Path) -> pd.DataFrame:
    """strategy_bets inner-joined to the meta-selected walk-forward path."""
    bets = pd.read_parquet(exp / "strategy_bets.parquet")
    sel = pd.read_parquet(exp / "strategy_selected.parquet")
    keys = (sel.loc[sel["family"] == FAMILY, ["family", "season", "halflife"]]
               .drop_duplicates())
    honest = bets.merge(keys, on=["family", "season", "halflife"], how="inner")
    if honest.empty:
        die("the honest join produced no rows — check strategy_selected.parquet")
    if honest["game_id"].duplicated().any():
        die("duplicate game_id in the honest ledger; the join key is wrong")
    return honest


def team_names(raw: Path) -> dict[int, str]:
    """ESPN team id -> the school name the live cards use ("North Carolina").

    `location` is the column that matches the pipeline's `away.name` / `home.name`;
    `display_name` would append the mascot and `short_name` abbreviates States.
    """
    cols = ["team_id", "location", "short_name", "display_name"]
    frames = []
    for year in NAME_SEASONS:
        f = raw / f"teams_{year}.parquet"
        if f.exists():
            frames.append(pd.read_parquet(f, columns=cols))
    if not frames:
        die(f"no teams_*.parquet under {raw}")
    t = pd.concat(frames, ignore_index=True).drop_duplicates("team_id")
    name = (t["location"].fillna(t["short_name"]).fillna(t["display_name"])
            .astype(str).str.strip())
    return dict(zip(t["team_id"].astype(int), name))


def build_bets(exp: Path, raw: Path) -> tuple[list[dict], dict]:
    honest = load_honest_ledger(exp)

    panel = pd.read_parquet(exp / "strategy_panel.parquet",
                            columns=["game_id", "date", "line_m", "actual_m",
                                     "scalar_adj", "player_delta"])
    games = pd.read_parquet(exp / "games.parquet",
                            columns=["game_id", "home_id", "away_id",
                                     "home_score", "away_score", "spread_close",
                                     "neutral"])
    names = team_names(raw)

    df = (honest.merge(panel, on="game_id", how="left", validate="one_to_one")
                .merge(games, on="game_id", how="left", validate="one_to_one"))
    missing = df["date"].isna().sum() + df["home_id"].isna().sum()
    if missing:
        die(f"{missing} ledger rows did not join to the panel/games metadata")

    # the gate value the rule actually tested: scalar + 0.170 * player impact.
    # PLAYER_W is restated rather than imported so this file stands alone if the
    # study is re-run; it is asserted against the module below.
    df["gate_value"] = (df["scalar_adj"].fillna(0.0)
                        + 0.170 * df["player_delta"].fillna(0.0))
    df["result_code"] = (df["side"].astype(int) * df["cover"].astype(int))

    unresolved = sorted({int(i) for i in
                         pd.concat([df["home_id"], df["away_id"]]).unique()
                         if int(i) not in names})
    if unresolved:
        die(f"{len(unresolved)} team ids have no display name: {unresolved[:6]}")

    rows = []
    for r in df.itertuples(index=False):
        home = names[int(r.home_id)]
        away = names[int(r.away_id)]
        side_home = int(r.side) > 0
        # spread_close is home-relative; the side we backed gets its own number
        line_home = None if pd.isna(r.spread_close) else round(float(r.spread_close), 1)
        side_line = None if line_home is None else (line_home if side_home else -line_home)
        result = {1: "win", -1: "loss", 0: "push"}[int(r.result_code)]
        rows.append({
            "date": pd.Timestamp(r.date).strftime("%Y-%m-%d"),
            "season": int(r.season),
            "away": away,
            "home": home,
            "neutral": bool(r.neutral),
            "line_home": line_home,
            "side": "home" if side_home else "away",
            "side_label": f"{home if side_home else away} {spread_str(side_line)}",
            "edge": round(abs(float(r.signal)), 2),
            "availability_term": round(abs(float(r.gate_value)), 2),
            "final_home": None if pd.isna(r.home_score) else int(r.home_score),
            "final_away": None if pd.isna(r.away_score) else int(r.away_score),
            "result": result,
            "units": round(units_for(result), 3),
            "config": str(r.config),
        })

    rows.sort(key=lambda b: (b["date"], b["home"]), reverse=True)   # newest first

    by_season = {}
    for s in sorted({b["season"] for b in rows}):
        by_season[str(s)] = tally([b["result"] for b in rows if b["season"] == s])

    dates = sorted(b["date"] for b in rows)
    seasons = sorted(by_season)
    summary = tally([b["result"] for b in rows])
    # season N is the (N-1)-N season, so label the span the way the site does
    summary["span"] = (f"{int(seasons[0]) - 1}–{seasons[0][2:]}"
                       f" → {int(seasons[-1]) - 1}–{seasons[-1][2:]}")
    summary["first_date"] = dates[0]
    summary["last_date"] = dates[-1]
    summary["seasons"] = len(by_season)
    summary["configs"] = sorted({b["config"] for b in rows})
    summary["rule_config"] = RULE_CONFIG
    summary["by_season"] = by_season
    return rows, summary


# ----------------------------------------------------------- gate sweep

def gate_sensitivity(cbb: Path) -> list[dict]:
    """Sweep the availability gate, everything else held at the rule's values.

    Reuses `hoops.exp.strategy` so the sides are produced by the same code the
    study used — cloning the rule's config row and varying `agree_abs` only.
    """
    sys.path.insert(0, str(cbb / "src"))
    try:
        from hoops.exp import strategy as S
        from hoops.exp import edges as E
    except ImportError as exc:                                  # pragma: no cover
        die(f"cannot import hoops.exp.strategy from {cbb / 'src'}: {exc}")

    if abs(S.PLAYER_W - 0.170) > 1e-9:
        die(f"PLAYER_W moved to {S.PLAYER_W}; the gate value here assumes 0.170")

    panel = S.load_panel()
    cfgs = S.enumerate_configs()
    base = cfgs.loc[cfgs["config"] == RULE_CONFIG]
    if base.empty:
        die(f"{RULE_CONFIG} is not in enumerate_configs()")
    base = base.iloc[0]

    clones = []
    for g in GATES:
        row = base.to_dict()
        row["agree_abs"] = float(g)
        row["config"] = (f"adj:cons3:x3:sprd12:agr{g:g}" if g
                         else "adj:cons3:x3:sprd12")
        clones.append(row)
    cfg = pd.DataFrame(clones)

    sides = S.sides_for(panel, cfg)                        # (n_games, n_gates)
    cover = np.sign((panel["actual_m"] - panel["line_m"]).to_numpy(float))
    season = panel["season"].to_numpy(int)

    out = []
    for j, g in enumerate(GATES):
        side = sides[:, j].astype(int)
        for arm, seasons in ARMS.items():
            m = (side != 0) & np.isin(season, list(seasons))
            res = side[m] * cover[m]
            w = int((res > 0).sum())
            l = int((res < 0).sum())
            p = int((res == 0).sum())
            dec, n = w + l, w + l + p
            lo, hi = E.clopper_pearson(w, dec) if dec else (float("nan"),) * 2
            units = w * WIN_UNITS + l * LOSS_UNITS
            out.append({
                "gate": float(g),
                "arm": arm,
                "bets": n, "wins": w, "losses": l, "pushes": p,
                "win_pct": round(100 * w / dec, 2) if dec else None,
                "ci95": [round(100 * lo, 1), round(100 * hi, 1)] if dec else None,
                "roi_pct": round(100 * units / n, 2) if n else None,
            })
    return out


# ------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cbb-rapm", type=Path, default=DEFAULT_CBB,
                    help="path to the cbb-rapm checkout (read-only)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    cbb = args.cbb_rapm.resolve()
    exp, raw = cbb / "data" / "mbb" / "exp", cbb / "data" / "mbb" / "raw"
    for p in (exp / "strategy_bets.parquet", exp / "strategy_selected.parquet",
              exp / "strategy_panel.parquet", exp / "games.parquet"):
        if not p.exists():
            die(f"missing {p}")

    bets, summary = build_bets(exp, raw)
    print(f"  honest ledger: {summary['bets']} bets "
          f"{summary['wins']}-{summary['losses']}-{summary['pushes']} "
          f"({summary['win_pct']}%, ROI {summary['roi_pct']}%) "
          f"{summary['first_date']} → {summary['last_date']}")

    gates = gate_sensitivity(cbb)
    rule = [r for r in gates if r["gate"] == 0.5 and r["arm"] == "pooled"]
    if rule:
        print(f"  gate sweep: rule row (0.5, pooled) = {rule[0]['bets']} bets, "
              f"{rule[0]['win_pct']}%")

    doc = {
        "generated_at": pd.Timestamp.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "cbb-rapm strategy study — strategy_bets ⋈ strategy_selected"
                  f" (family={FAMILY}), walk-forward config and half-life",
        "hindsight": ("Availability in these bets is derived from the box score "
                      "of the game being predicted, i.e. perfect foresight. "
                      "This is an upper bound under ideal information, not a "
                      "forecast of live performance."),
        "summary": summary,
        "gate_sensitivity": gates,
        "bets": bets,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(doc, separators=(",", ":")) + "\n"
    args.out.write_text(payload)
    kb = args.out.stat().st_size / 1024
    print(f"  wrote {args.out} ({kb:.1f} KB, {len(bets)} bets, {len(gates)} gate rows)")

    # the ?dev=1 fixture root mirrors the live file for this one artifact: the
    # backtest is history, so there is nothing to invent a fixture for
    dev = REPO / "site" / "dev-data"
    if args.out == DEFAULT_OUT and dev.is_dir():
        (dev / "backtest.json").write_text(payload)
        print(f"  mirrored to {dev / 'backtest.json'} (for ?dev=1)")

    if kb > 300:
        die(f"backtest.json is {kb:.0f} KB — over the 300 KB budget")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
