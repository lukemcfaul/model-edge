"""The precommitted bet rule, the day file, the index, and the ledger.

The rule (cbb-rapm `docs/reports/strategy.md` section 8.1, restated by
`docs/CONTRACT.md`), applied to every candidate:

    line_m    = -line_home                      the market's implied home margin
    avail     = -5.94 * net_abs_share + 0.170 * player_delta
    model     = mean(bayes, effridge, elo) + avail     ("model_margin_home")
    edge      = model - line_m                        points of home margin

    BET sign(edge)  -- + = home, - = away --  IF AND ONLY IF
      (1) |edge|  >= 3.0
      (2) |line_m| <= 12.0
      (3) |avail| >= 0.1  AND  sign(avail) == sign(edge)
      (4) the game is lined and D1-vs-D1          (enforced by `slate`)
      (5) one flat unit at -110

Note on the contract's worked example: its `edge` of 4.7 is `model_margin_home -
line_home`, while its own formula comment - and the rulebook the rule comes from
- say `model_margin_home - (-line_home)`. The **formula** is authoritative here,
because `line_m = -spread_close` is what the -5.94/0.170 coefficients and the
3-point threshold were fitted against; the example's arithmetic (and its
`side_label`, which hands the home favourite a plus number) does not survive its
own sign convention.

A candidate that fails is reported as a **near miss** when the model had
something to say about it at all - `|edge| >= 2.0` - with `failed` listing every
filter it tripped: `"edge<3"`, `"spread>12"`, `"gate"`. Candidates with no edge
are counted but not listed, so the day file stays about the bets.

Grading
-------
`grade(day)` re-reads a previous day's file, pulls that date's ESPN finals, and
folds the results into `site/data/ledger.json`. Flat 1u at -110:
**win +0.909, loss -1.0, push 0.0**, `pending` until ESPN marks the game
complete. The ledger is append-only on `(date, game_id)`: a pending row is
updated in place when the final lands, a settled row is never rewritten.

Cover arithmetic, once: the home side's ATS result is
`(final_home - final_away) + line_home`; positive means the home side covered,
zero is a push, and the away side is its negative.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

from . import config, slate

#: the rule's own thresholds
EDGE_MIN = 3.0
SPREAD_MAX = 12.0
GATE_MIN = 0.1  # re-precommitted from 0.5 on 2026-12-12, before any live bet was graded

#: a failing candidate is only *reported* as a near miss above this edge
NEAR_EDGE = 2.0

#: -110 flat: 10/11 on a win
WIN_UNITS = round(10.0 / 11.0, 3)      # 0.909


# ---------------------------------------------------------------- formatting

def _fmt_spread(x: float) -> str:
    """`-3.5`, `+3.5`, `PK` - the way a ticket is written."""
    if abs(x) < 1e-9:
        return "PK"
    return f"{x:+.1f}".replace(".0", "") if abs(x) % 1 == 0 else f"{x:+.1f}"


def side_label(game, side: str) -> str:
    """`"Creighton -1.5"` - the bet side's own team name and its own number."""
    team = game.home if side == "home" else game.away
    pt = float(game.line_home) if side == "home" else -float(game.line_home)
    return f"{team.get('name')} {_fmt_spread(pt)}"


# ---------------------------------------------------------------- the rule

def evaluate(game, mean_margin: float, avail) -> dict | None:
    """One candidate -> a card, or None when the model could not price it.

    `avail` is a `availability.GameAvailability`. The returned dict is the day
    file's bet shape plus `failed` (empty for a real bet) and the raw model
    margins, which the caller strips or keeps.
    """
    if mean_margin is None or not np.isfinite(mean_margin):
        return None
    line_home = float(game.line_home)
    line_m = -line_home
    term = float(avail.term)
    model = float(mean_margin) + term
    edge = model - line_m
    side = "home" if edge > 0 else "away"

    failed: list[str] = []
    if abs(edge) < EDGE_MIN:
        failed.append("edge<3")
    if abs(line_m) > SPREAD_MAX:
        failed.append("spread>12")
    if not (abs(term) >= GATE_MIN and np.sign(term) == np.sign(edge) and edge != 0):
        failed.append("gate")

    return {
        "game_id": int(game.game_id),
        "tip_et": game.tip_et,
        "away": game.team_json("away"),
        "home": game.team_json("home"),
        "line_home": round(line_home, 2),
        "book": game.book,
        "model_margin_home": round(model, 2),
        "edge": round(edge, 2),
        "side": side,
        "side_label": side_label(game, side),
        "availability_term": round(term, 2),
        "injuries": avail.injuries_json(),
        "failed": failed,
    }


def select(candidates, preds, availability) -> tuple[list[dict], list[dict], dict]:
    """Split the candidates into `(bets, near_misses, counts)`.

    `preds` is `models.predict`'s frame, `availability` is
    `{game_id -> GameAvailability}`.
    """
    margins = {int(r.game_id): (None if not np.isfinite(r.mean_margin)
                                else float(r.mean_margin))
               for r in preds.itertuples()} if len(preds) else {}
    bets: list[dict] = []
    near: list[dict] = []
    counts = {"unpriced": 0, "failed": 0, "failed_no_edge": 0}
    for g in candidates:
        gid = int(g.game_id)
        av = availability.get(gid)
        card = evaluate(g, margins.get(gid), av) if av is not None else None
        if card is None:
            counts["unpriced"] += 1
            continue
        if not card["failed"]:
            card.pop("failed")
            bets.append(card)
            continue
        counts["failed"] += 1
        if abs(card["edge"]) >= NEAR_EDGE:
            near.append(card)
        else:
            counts["failed_no_edge"] += 1
    bets.sort(key=lambda c: -abs(c["edge"]))
    near.sort(key=lambda c: -abs(c["edge"]))
    return bets, near, counts


# ---------------------------------------------------------------- the day file

def day_path(day: date) -> Path:
    return config.days_dir() / f"{day.isoformat()}.json"


def write_day(day: date, bets: list[dict], near: list[dict], slate_size: int,
              candidates: int, injury_mode: str, extra: dict | None = None,
              verbose: bool = True):
    """Write `site/data/days/YYYY-MM-DD.json` and refresh `site/data/index.json`."""
    doc = {
        "date": day.isoformat(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "injury_mode": injury_mode,
        "bets": bets,
        "near_misses": near,
        "slate_size": int(slate_size),
        "candidates": int(candidates),
    }
    if extra:
        doc["meta"] = extra
    config.days_dir().mkdir(parents=True, exist_ok=True)
    p = day_path(day)
    p.write_text(json.dumps(doc, indent=1) + "\n")
    write_index(verbose=False)
    if verbose:
        print(f"[bets] wrote {p} ({len(bets)} bets, {len(near)} near misses)")
    return doc


def write_index(verbose: bool = True):
    """`{"days": [...]}`, newest first, from whatever day files exist."""
    config.days_dir().mkdir(parents=True, exist_ok=True)
    days = sorted((p.stem for p in config.days_dir().glob("*.json")), reverse=True)
    config.index_path().write_text(json.dumps({"days": days}, indent=1) + "\n")
    if verbose:
        print(f"[bets] wrote {config.index_path()} ({len(days)} days)")
    return days


def read_day(day: date) -> dict | None:
    p = day_path(day)
    return json.loads(p.read_text()) if p.exists() else None


# ---------------------------------------------------------------- grading

def finals(day: date, refresh: bool = True) -> dict[int, dict]:
    """`{game_id -> {"home": int, "away": int, "completed": bool}}` from ESPN."""
    data = slate.espn_scoreboard(day, refresh=refresh)
    out: dict[int, dict] = {}
    for ev in data.get("events") or []:
        comp = (ev.get("competitions") or [{}])[0]
        stype = ((comp.get("status") or ev.get("status") or {}).get("type") or {})
        rec: dict = {"completed": bool(stype.get("completed"))}
        for c in comp.get("competitors", []):
            try:
                rec[str(c.get("homeAway"))] = int(c.get("score"))
            except (TypeError, ValueError):
                rec[str(c.get("homeAway"))] = None
        try:
            out[int(ev.get("id"))] = rec
        except (TypeError, ValueError):
            continue
    return out


def settle(line_home: float, side: str, final_home: int, final_away: int) -> tuple[str, float]:
    """`(result, units)` for one settled bet at -110 flat."""
    ats = (float(final_home) - float(final_away)) + float(line_home)
    if side == "away":
        ats = -ats
    if abs(ats) < 1e-9:
        return "push", 0.0
    return ("win", WIN_UNITS) if ats > 0 else ("loss", -1.0)


def empty_ledger() -> dict:
    return {"record": {"wins": 0, "losses": 0, "pushes": 0, "units": 0.0},
            "by_season": {}, "bets": []}


def read_ledger() -> dict:
    if config.ledger_path().exists():
        try:
            return json.loads(config.ledger_path().read_text())
        except json.JSONDecodeError:
            pass
    return empty_ledger()


def _recount(ledger: dict) -> dict:
    """Rebuild `record` and `by_season` from `bets` - the rows are the truth."""
    rec = {"wins": 0, "losses": 0, "pushes": 0, "units": 0.0}
    by: dict[str, dict] = {}
    for b in ledger["bets"]:
        r = b.get("result")
        if r not in ("win", "loss", "push"):
            continue
        season = str(config.season_of(config.parse_date(b["date"])))
        s = by.setdefault(season, {"wins": 0, "losses": 0, "pushes": 0, "units": 0.0})
        key = {"win": "wins", "loss": "losses", "push": "pushes"}[r]
        rec[key] += 1
        s[key] += 1
        rec["units"] += float(b.get("units") or 0.0)
        s["units"] += float(b.get("units") or 0.0)
    rec["units"] = round(rec["units"], 3)
    for s in by.values():
        s["units"] = round(s["units"], 3)
    ledger["record"] = rec
    ledger["by_season"] = dict(sorted(by.items()))
    return ledger


def grade(day: date, verbose: bool = True) -> dict:
    """Grade one day's bets into the ledger. Safe to re-run; pending stays pending."""
    doc = read_day(day)
    ledger = read_ledger()
    if not doc or not doc.get("bets"):
        if verbose:
            print(f"[grade] {day}: nothing to grade")
        return _write_ledger(_recount(ledger), verbose=verbose)
    fin = finals(day)
    by_key = {(b["date"], int(b["game_id"])): b for b in ledger["bets"]}
    n_new = n_settled = 0
    for bet in doc["bets"]:
        gid = int(bet["game_id"])
        key = (doc["date"], gid)
        row = by_key.get(key)
        if row is None:
            row = {"date": doc["date"], "game_id": gid,
                   "side_label": bet["side_label"], "line_home": bet["line_home"],
                   "edge": bet["edge"], "final_home": None, "final_away": None,
                   "result": "pending", "units": 0.0}
            ledger["bets"].append(row)
            by_key[key] = row
            n_new += 1
        if row["result"] != "pending":
            continue
        f = fin.get(gid)
        if not f or not f.get("completed") or f.get("home") is None \
                or f.get("away") is None:
            continue
        result, units = settle(bet["line_home"], bet["side"], f["home"], f["away"])
        row.update({"final_home": int(f["home"]), "final_away": int(f["away"]),
                    "result": result, "units": units})
        n_settled += 1
    ledger["bets"].sort(key=lambda b: (b["date"], b["game_id"]))
    out = _write_ledger(_recount(ledger), verbose=False)
    if verbose:
        r = out["record"]
        print(f"[grade] {day}: +{n_new} rows, {n_settled} settled | "
              f"ledger {r['wins']}-{r['losses']}-{r['pushes']} "
              f"({r['units']:+.3f}u, {sum(1 for b in out['bets'] if b['result'] == 'pending')} pending)")
    return out


def _write_ledger(ledger: dict, verbose: bool = True) -> dict:
    config.site_data().mkdir(parents=True, exist_ok=True)
    config.ledger_path().write_text(json.dumps(ledger, indent=1) + "\n")
    if verbose:
        print(f"[grade] wrote {config.ledger_path()}")
    return ledger


def main() -> None:                                    # pragma: no cover
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline.bets")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("grade")
    g.add_argument("--date", required=True)
    sub.add_parser("index")
    a = ap.parse_args()
    if a.cmd == "grade":
        grade(config.parse_date(a.date))
    else:
        write_index()


if __name__ == "__main__":                             # pragma: no cover
    main()
