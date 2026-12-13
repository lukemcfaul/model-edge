"""The precommitted rule's gating, the day file, and the -110 grading math.

Nothing here touches the network or the lake: the availability term is injected
as a plain `GameAvailability`, the model margin as a one-row frame, and ESPN's
finals are stubbed.
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from conftest import TODAY, game
from pipeline import availability as A
from pipeline import bets, config


def avail(term_points: float, game_id: int = 1) -> A.GameAvailability:
    """A `GameAvailability` whose `term` is exactly `term_points`.

    Routed through `net_abs_share` so the object stays internally consistent:
    `term = -5.94 * net_abs_share`, hence `net = -term / 5.94`.
    """
    ga = A.GameAvailability(game_id=game_id)
    net = term_points / A.SCALAR_SLOPE          # negative term => home shorthanded
    ga.abs_share_home = max(net, 0.0)
    ga.abs_share_away = max(-net, 0.0)
    assert ga.term == pytest.approx(term_points)
    return ga


def preds(game_id: int, mean: float) -> pd.DataFrame:
    return pd.DataFrame({"game_id": [game_id], "mean_margin": [mean],
                         "n_models": [3]})


def pick(line: float, mean: float, term: float, **kw):
    g = game(line=line, book="consensus(5)", **kw)
    bs, near, counts = bets.select([g], preds(1, mean), {1: avail(term)})
    return bs, near, counts


# ----------------------------------------------------------------- the rule

def test_a_qualifying_bet_is_emitted():
    """Home favoured by 4, model says 8.5 after a +1.2 home-friendly term."""
    bs, near, _ = pick(line=-4.0, mean=7.3, term=1.2)
    assert len(bs) == 1 and not near
    b = bs[0]
    assert b["model_margin_home"] == pytest.approx(8.5)
    assert b["edge"] == pytest.approx(4.5)        # 8.5 - (+4.0)
    assert b["side"] == "home"
    assert b["side_label"] == "Home U -4"
    assert b["availability_term"] == pytest.approx(1.2)
    assert "failed" not in b


def test_the_away_side_and_its_label():
    """A negative edge buys the away side, written with its own plus number."""
    bs, _, _ = pick(line=-3.5, mean=-1.0, term=-1.0)
    b = bs[0]
    assert b["side"] == "away" and b["side_label"] == "Away U +3.5"
    assert b["edge"] == pytest.approx(-2.0 - 3.5)


def test_edge_below_three_fails():
    bs, near, _ = pick(line=-4.0, mean=5.9, term=1.0)   # edge = 2.9
    assert not bs
    assert near[0]["failed"] == ["edge<3"]


def test_spread_above_twelve_fails():
    """|line_m| <= 12 is inclusive, so 12.5 fails and 12.0 does not."""
    bs, near, _ = pick(line=-12.5, mean=17.5, term=1.0)
    assert not bs and "spread>12" in near[0]["failed"]
    bs, _, _ = pick(line=-12.0, mean=17.0, term=1.0)
    assert len(bs) == 1


def test_gate_fails_below_half_a_point():
    """|avail| >= 0.5, inclusive."""
    bs, near, _ = pick(line=-4.0, mean=8.0, term=0.49)
    assert not bs and near[0]["failed"] == ["gate"]
    bs, _, _ = pick(line=-4.0, mean=8.0, term=0.50)
    assert len(bs) == 1


def test_gate_fails_when_the_term_points_the_other_way():
    """A big edge with the availability signal disagreeing is not a bet."""
    bs, near, _ = pick(line=-4.0, mean=9.0, term=-1.5)   # edge +3.5, term -1.5
    assert not bs
    assert near[0]["failed"] == ["gate"]
    assert near[0]["edge"] > 0 > near[0]["availability_term"]


def test_zero_availability_never_bets():
    """No injury information at all means the gate can never open."""
    bs, near, _ = pick(line=-2.0, mean=12.0, term=0.0)
    assert not bs and near[0]["failed"] == ["gate"]


def test_a_candidate_with_no_edge_is_counted_but_not_listed():
    bs, near, counts = pick(line=-4.0, mean=4.5, term=0.0)   # edge 0.5
    assert not bs and not near
    assert counts == {"unpriced": 0, "failed": 1, "failed_no_edge": 1}


def test_an_unpriced_game_is_skipped():
    g = game(line=-4.0, book="x")
    empty = pd.DataFrame({"game_id": [1], "mean_margin": [float("nan")],
                          "n_models": [0]})
    bs, near, counts = bets.select([g], empty, {1: avail(1.0)})
    assert not bs and not near and counts["unpriced"] == 1


def test_the_rule_uses_minus_spread_as_the_market_margin():
    """`edge = model - (-line_home)`: a home dog at +6 needs a model above -6."""
    bs, _, _ = pick(line=+6.0, mean=-1.0, term=+0.6)
    b = bs[0]
    assert b["model_margin_home"] == pytest.approx(-0.4)
    assert b["edge"] == pytest.approx(-0.4 + 6.0)
    assert b["side"] == "home" and b["side_label"] == "Home U +6"


def test_thresholds_match_the_contract():
    assert (bets.EDGE_MIN, bets.SPREAD_MAX, bets.GATE_MIN) == (3.0, 12.0, 0.5)
    assert bets.WIN_UNITS == pytest.approx(0.909, abs=5e-4)


# ------------------------------------------------------------- the day file

def test_day_file_and_index_match_the_contract():
    bs, near, _ = pick(line=-4.0, mean=7.3, term=1.2)
    doc = bets.write_day(TODAY, bs, near, slate_size=62, candidates=18,
                         injury_mode="proxy_only", verbose=False)
    on_disk = json.loads(bets.day_path(TODAY).read_text())
    assert on_disk == doc
    assert set(doc) >= {"date", "generated_at", "injury_mode", "bets",
                        "near_misses", "slate_size", "candidates"}
    assert doc["date"] == TODAY.isoformat()
    assert doc["generated_at"].endswith("Z")
    assert doc["injury_mode"] in ("sonnet", "proxy_only")
    assert set(doc["bets"][0]) == {
        "game_id", "tip_et", "away", "home", "line_home", "book",
        "model_margin_home", "edge", "side", "side_label", "availability_term",
        "injuries"}
    assert set(doc["bets"][0]["home"]) == {"team_id", "name", "conf", "rank"}
    assert json.loads(config.index_path().read_text()) == {"days": [TODAY.isoformat()]}


def test_index_is_newest_first():
    for d in ("2026-12-10", "2026-12-12", "2026-12-11"):
        bets.write_day(config.parse_date(d), [], [], 1, 0, "proxy_only",
                       verbose=False)
    assert bets.write_index(verbose=False) == ["2026-12-12", "2026-12-11",
                                               "2026-12-10"]


# ---------------------------------------------------------------- grading

@pytest.mark.parametrize(
    "line_home,side,fh,fa,result,units",
    [
        (-3.5, "home", 78, 74, "win", 0.909),     # home -3.5 wins by 4
        (-3.5, "home", 78, 75, "loss", -1.0),     # covers by -0.5
        (-3.5, "away", 78, 75, "win", 0.909),
        (-4.0, "home", 78, 74, "push", 0.0),      # exactly on the number
        (-4.0, "away", 78, 74, "push", 0.0),
        (+6.0, "home", 70, 74, "win", 0.909),     # home dog loses by 4, covers 6
        (+6.0, "home", 70, 78, "loss", -1.0),
        (0.0, "home", 70, 70, "push", 0.0),       # pick'em, overtime-less tie
    ])
def test_settle(line_home, side, fh, fa, result, units):
    got, u = bets.settle(line_home, side, fh, fa)
    assert (got, u) == (result, pytest.approx(units))


def _day_with_bet(monkeypatch, line_home=-3.5, side="home", final=None,
                  completed=True, day=TODAY):
    bet = {"game_id": 7, "tip_et": "", "away": {}, "home": {},
           "line_home": line_home, "book": "x", "model_margin_home": 0.0,
           "edge": 4.7, "side": side, "side_label": "Home U -3.5",
           "availability_term": 1.0, "injuries": []}
    bets.write_day(day, [bet], [], 10, 1, "proxy_only", verbose=False)
    fin = {} if final is None else {7: {"home": final[0], "away": final[1],
                                        "completed": completed}}
    monkeypatch.setattr(bets, "finals", lambda d, refresh=True: fin)
    return bet


def test_grading_settles_and_totals(monkeypatch):
    _day_with_bet(monkeypatch, final=(78, 74))
    led = bets.grade(TODAY, verbose=False)
    assert led["record"] == {"wins": 1, "losses": 0, "pushes": 0, "units": 0.909}
    assert led["by_season"] == {"2027": {"wins": 1, "losses": 0, "pushes": 0,
                                        "units": 0.909}}
    row = led["bets"][0]
    assert row["result"] == "win" and row["final_home"] == 78
    assert set(row) == {"date", "game_id", "side_label", "line_home", "edge",
                        "final_home", "final_away", "result", "units"}


def test_grading_a_push_scores_zero(monkeypatch):
    _day_with_bet(monkeypatch, line_home=-4.0, final=(78, 74))
    led = bets.grade(TODAY, verbose=False)
    assert led["record"] == {"wins": 0, "losses": 0, "pushes": 1, "units": 0.0}
    assert led["bets"][0]["result"] == "push"


def test_an_unfinished_game_stays_pending(monkeypatch):
    _day_with_bet(monkeypatch, final=(50, 48), completed=False)
    led = bets.grade(TODAY, verbose=False)
    assert led["bets"][0]["result"] == "pending"
    assert led["record"]["units"] == 0.0


def test_grading_is_idempotent_and_settles_later(monkeypatch):
    """A re-run must not double-count, and a pending row settles when it can."""
    _day_with_bet(monkeypatch, final=None)
    bets.grade(TODAY, verbose=False)
    led = bets.grade(TODAY, verbose=False)
    assert len(led["bets"]) == 1 and led["bets"][0]["result"] == "pending"
    monkeypatch.setattr(bets, "finals",
                        lambda d, refresh=True: {7: {"home": 78, "away": 74,
                                                     "completed": True}})
    led = bets.grade(TODAY, verbose=False)
    assert led["record"]["wins"] == 1
    led = bets.grade(TODAY, verbose=False)
    assert led["record"]["wins"] == 1 and len(led["bets"]) == 1


def test_grading_a_day_with_no_file_is_a_no_op(monkeypatch):
    led = bets.grade(config.parse_date("2020-01-01"), verbose=False)
    assert led == bets.empty_ledger()
