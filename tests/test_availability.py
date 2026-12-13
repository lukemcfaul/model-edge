"""The six availability cases of `docs/CONTRACT.md`, plus the adjustment math.

Every frame here is hand-built. The point of the file is that the rules do
exactly what the contract says and nothing cleverer:

    1. report out            -> OUT   (source "report")
    2. report questionable, played the previous game      -> AVAILABLE
    3. report questionable, did NOT play the previous game -> OUT
    4. report probable       -> AVAILABLE
    5. no report, mpg > 20, did not play the previous game -> OUT ("proxy")
    6. no report, low mpg, did not play the previous game  -> AVAILABLE
"""
from __future__ import annotations

import pytest

from conftest import TODAY, game, impact_snapshot, make_team_season, team_days
from pipeline import availability as A

HOME, AWAY = 100, 200

#: five starters at 30 minutes plus a 12-minute reserve, over six team games
STARTERS = [
    (1, "Alpha Able", [30, 30, 30, 30, 30, 30]),
    (2, "Bravo Best", [30, 30, 30, 30, 30, 30]),
    (3, "Charlie Cole", [30, 30, 30, 30, 30, 30]),
    (4, "Delta Dunn", [30, 30, 30, 30, 30, 30]),
    (5, "Echo East", [30, 30, 30, 30, 30, 30]),
    (6, "Foxtrot Few", [12, 12, 12, 12, 12, 12]),
]


def roster_with(missing_last: int | None = None, low_minutes: int | None = None):
    """The standard team, optionally with one player sitting out the last game."""
    players = []
    for aid, name, mins in STARTERS:
        mins = list(mins)
        if aid == low_minutes:
            mins = [8, 8, 8, 8, 8, 8]          # 8 mpg: under rule 2's threshold
        if aid == missing_last:
            mins[-1] = 0.0
        players.append((aid, name, mins))
    return team_days(HOME, players)


def av(ts, reports=None, home=HOME, away=AWAY):
    g = game(home_id=home, away_id=away, line=-3.0, book="x")
    return A.evaluate([g], TODAY, reports=reports, season_box=ts, verbose=False)[1]


def out_names(result) -> set[str]:
    return {a.player for a in result.absences}


def rep(player: str, status: str, team_id: int = HOME, note: str = "src, Dec 11"):
    return [{"game_id": 1, "reports": [{"team_id": team_id, "player": player,
                                        "status": status, "note": note}]}]


# ----------------------------------------------------------------- rule 1

def test_case1_report_out_is_out(box_dir):
    """Case 1: a reported `out` is OUT whether or not he played the last game."""
    ts = make_team_season(roster_with(), box_dir)
    r = av(ts, rep("Alpha Able", "out"))
    assert out_names(r) == {"Alpha Able"}
    a = r.absences[0]
    assert a.source == "report" and a.note == "src, Dec 11"
    assert a.mpg == pytest.approx(30.0)
    assert a.rotation is True


def test_case1b_doubtful_is_out(box_dir):
    ts = make_team_season(roster_with(), box_dir)
    assert out_names(av(ts, rep("Bravo Best", "doubtful"))) == {"Bravo Best"}


def test_case2_questionable_who_played_is_available(box_dir):
    """Case 2: questionable + played the previous game -> AVAILABLE."""
    ts = make_team_season(roster_with(), box_dir)
    assert out_names(av(ts, rep("Alpha Able", "questionable"))) == set()


def test_case3_questionable_who_sat_is_out(box_dir):
    """Case 3: questionable + did NOT play the previous game -> OUT."""
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    r = av(ts, rep("Alpha Able", "questionable"))
    assert out_names(r) == {"Alpha Able"}
    assert r.absences[0].source == "report"


def test_case4_probable_is_available(box_dir):
    """Case 4: probable/available -> AVAILABLE, and rule 2 does not re-judge him."""
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    for status in ("probable", "available"):
        assert out_names(av(ts, rep("Alpha Able", status))) == set(), status


# ----------------------------------------------------------------- rule 2

def test_case5_no_report_over_20mpg_who_sat_is_out(box_dir):
    """Case 5: no report, mpg > 20, missed the previous game -> OUT via proxy."""
    ts = make_team_season(roster_with(missing_last=3), box_dir)
    r = av(ts, None)
    assert out_names(r) == {"Charlie Cole"}
    a = r.absences[0]
    assert a.source == "proxy"
    assert "did not play" in a.note and "no report" in a.note


def test_case6_no_report_low_mpg_who_sat_is_available(box_dir):
    """Case 6: no report, 8 mpg, missed the previous game -> AVAILABLE."""
    ts = make_team_season(roster_with(missing_last=6, low_minutes=6), box_dir)
    assert out_names(av(ts, None)) == set()


def test_no_report_status_falls_through_to_rule2(box_dir):
    """An explicit `no_report` is not information: rule 2 still applies."""
    ts = make_team_season(roster_with(missing_last=3), box_dir)
    r = av(ts, rep("Charlie Cole", "no_report"))
    assert out_names(r) == {"Charlie Cole"}
    assert r.absences[0].source == "proxy"


def test_playing_the_last_game_blocks_rule2(box_dir):
    """A 30-mpg man who played last night is never OUT without a report."""
    ts = make_team_season(roster_with(), box_dir)
    assert out_names(av(ts, None)) == set()


def test_report_overrides_proxy_for_the_same_player(box_dir):
    """Rule 1 claims a player; rule 2 must not re-examine him."""
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    r = av(ts, rep("Alpha Able", "probable"))
    assert out_names(r) == set()
    assert r.mode == "report"


def test_initial_and_surname_name_forms_resolve(box_dir):
    """The contract's own example writes `J. Smith`; both forms must land."""
    ts = make_team_season(roster_with(), box_dir)
    for written in ("A. Able", "Alpha Able", "Able"):
        assert out_names(av(ts, rep(written, "out"))) == {"Alpha Able"}, written


# ----------------------------------------------------- shares and the term

def test_min_share_and_rotation_thresholds(box_dir):
    """`min_share` is minutes over the trailing window / team minutes in it."""
    ts = make_team_season(roster_with(), box_dir)
    t = ts.table(HOME)
    row = t[t["athlete_id"] == 1].iloc[0]
    assert row["min_share"] == pytest.approx(30.0 / 162.0)   # 5*30 + 12
    assert row["games_in_window"] == 6
    bench = t[t["athlete_id"] == 6].iloc[0]
    assert bench["min_share"] < A.ROTATION_MIN_SHARE          # 12/162 = 0.074


def test_bench_absence_contributes_no_share(box_dir):
    """A sub-rotation absence is OUT-able but worth zero share, by construction."""
    ts = make_team_season(roster_with(missing_last=6), box_dir)
    r = av(ts, rep("Foxtrot Few", "out"))
    assert out_names(r) == {"Foxtrot Few"}
    assert r.absences[0].rotation is False
    assert r.net_abs_share == 0.0


def test_net_share_is_home_minus_away(box_dir):
    """A home absence is positive net share; the same absence away is negative."""
    rows = roster_with(missing_last=1) + [
        dict(r, team_id=AWAY, athlete_id=r["athlete_id"] + 50)
        for r in roster_with()]
    ts = make_team_season(rows, box_dir)
    r = av(ts, rep("Alpha Able", "out", team_id=HOME))
    # he missed the last of six games, so 150 of the team's 942 window minutes
    assert r.abs_share_home == pytest.approx(150.0 / 942.0)
    assert r.abs_share_away == 0.0
    assert r.net_abs_share > 0


def test_term_is_the_published_formula(box_dir):
    """`-5.94 * net_abs_share + 0.170 * player_delta`, and the constants are pinned."""
    assert A.SCALAR_SLOPE == pytest.approx(-5.94)
    assert A.PLAYER_W == pytest.approx(0.170)
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    impact_snapshot([{"athlete_id": i, "net_impact": v} for i, v in
                     [(1, 6.0), (2, 0.0), (3, 0.0), (4, 0.0), (5, 0.0), (6, -4.0)]])
    r = av(ts, rep("Alpha Able", "out"))
    assert r.net_abs_share == pytest.approx(150.0 / 942.0)
    # replacement = 10th percentile of the snapshot = -4.0 + ... (computed below)
    expect = A.SCALAR_SLOPE * r.net_abs_share + A.PLAYER_W * r.player_delta
    assert r.term == pytest.approx(expect)
    # losing a +6.0 player for a replacement body costs the home side points
    assert r.player_delta < 0
    assert r.term < 0           # both terms fade the shorthanded home side


def test_a_one_sided_home_absence_fades_the_home_side(box_dir):
    """The sign convention cbb-rapm's own test pins: home out -> negative term."""
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    assert av(ts, rep("Alpha Able", "out")).term < 0


def test_unrated_player_is_league_average(box_dir):
    """No snapshot row -> 0.0 impact, so only the minute-share term moves."""
    ts = make_team_season(roster_with(missing_last=1), box_dir)
    r = av(ts, rep("Alpha Able", "out"))
    assert r.absences[0].net_impact == 0.0


# ------------------------------------------------------------------ the seam

def test_missing_injury_module_degrades_to_none(monkeypatch, box_dir):
    """No `pipeline.injuries` (or an exploding one) means proxy-only, not a crash."""
    import builtins
    real = builtins.__import__

    def boom(name, *a, **kw):
        if name.endswith("injuries") or name == "pipeline.injuries":
            raise ImportError("no module")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", boom)
    assert A.fetch_reports([game()], TODAY, verbose=False) is None


def test_checked_distinguishes_empty_reports_from_no_coverage(box_dir):
    """An empty `reports` array is "searched, found nothing"; absence is "not checked"."""
    ts = make_team_season(roster_with(), box_dir)
    g = game(line=-3.0, book="x")
    seen = A.evaluate([g], TODAY, reports=[{"game_id": 1, "reports": []}],
                      season_box=ts, verbose=False)[1]
    unseen = A.evaluate([g], TODAY, reports=[{"game_id": 999, "reports": []}],
                        season_box=ts, verbose=False)[1]
    assert seen.checked is True
    assert unseen.checked is False


def test_desk_candidates_carry_full_roster_and_priority_order(box_dir):
    """Majors first, then smallest |spread|, and every rostered player is listed."""
    ts = make_team_season(roster_with(), box_dir)
    mid = game(game_id=1, home_id=HOME, away_id=AWAY, line=-1.0, book="x")
    mid.home["conf"] = mid.away["conf"] = "MVC"
    big = game(game_id=2, home_id=HOME, away_id=AWAY, line=-9.0, book="x")
    big.home["conf"] = "Big Ten"
    out = A.desk_candidates([mid, big], ts)
    assert [c["game_id"] for c in out] == [2, 1]          # major first
    assert {p["player"] for p in out[0]["home"]["roster"]} == \
        {n for _, n, _ in STARTERS}
    assert all({"player", "mpg", "played_last_game"} <= set(p)
               for p in out[0]["home"]["roster"])
    assert out[0]["home"]["conference"] == "Big Ten"
