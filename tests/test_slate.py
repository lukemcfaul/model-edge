"""Slate assembly on fake feeds: name matching, consensus, orientation, candidates.

Both HTTP calls are stubbed, so these run offline and spend no API credits.
"""
from __future__ import annotations

import json

import pandas as pd
import pytest

from conftest import SEASON, TODAY
from pipeline import config, names, slate


# ------------------------------------------------------------ fake feeds

def espn_event(event_id, home, away, home_id, away_id, state="pre",
               tip="2026-12-12T23:00Z", neutral=False, rank_home=None,
               scores=(None, None)):
    def side(which, disp, tid, rank, score):
        loc, _, mascot = disp.rpartition(" ")
        return {"homeAway": which, "score": score,
                "curatedRank": {"current": rank or 99},
                "team": {"id": str(tid), "displayName": disp, "location": loc,
                         "name": mascot, "shortDisplayName": loc,
                         "abbreviation": loc[:3].upper(), "conferenceId": "2"}}
    return {"id": str(event_id), "date": tip, "season": {"year": SEASON},
            "competitions": [{
                "neutralSite": neutral, "conferenceCompetition": False,
                "status": {"type": {"state": state, "completed": state == "post"}},
                "competitors": [side("home", home, home_id, rank_home, scores[0]),
                                side("away", away, away_id, None, scores[1])]}]}


def odds_game(home, away, points: dict[str, tuple[float, float]],
              commence="2026-12-12T23:00:00Z"):
    """`points` is `{book: (home_point, away_point)}`."""
    return {"id": "x", "commence_time": commence, "home_team": home,
            "away_team": away,
            "bookmakers": [
                {"key": bk, "markets": [{"key": "spreads", "outcomes": [
                    {"name": home, "point": hp}, {"name": away, "point": ap}]}]}
                for bk, (hp, ap) in points.items()]}


@pytest.fixture
def feeds(monkeypatch):
    """Install stub feeds; the test fills `state["events"]`/`state["odds"]`."""
    state = {"events": [], "odds": []}
    monkeypatch.setattr(slate, "espn_scoreboard",
                        lambda day, refresh=True: {"events": state["events"]})
    monkeypatch.setattr(slate, "theodds_spreads",
                        lambda day, refresh=False: state["odds"])
    return state


@pytest.fixture
def d1(monkeypatch, sandbox):
    """A `teams_<season>.parquet` so the D1 and conference lookups have a source."""
    raw = config.raw_dir()
    pd.DataFrame({"team_id": [100, 200, 300],
                  "conference": ["ACC", "Big Ten", "MVC"],
                  "season": SEASON}).to_parquet(raw / f"teams_{SEASON}.parquet")
    return raw


# ------------------------------------------------------------ name matching

def test_normalise_folds_the_feeds_together():
    assert names.normalise("Arkansas St Red Wolves") == \
        names.normalise("Arkansas State Red Wolves")
    assert names.normalise("Boston Univ. Terriers") == \
        names.normalise("Boston University Terriers")
    assert names.normalise("Texas A&M Aggies") == names.normalise("Texas A and M Aggies")
    assert names.normalise("Hawai'i Rainbow Warriors") == "hawaii rainbow warriors"


def test_matcher_ladder(monkeypatch):
    """Crosswalk first, then the day's own names, then a guarded fuzzy fallback."""
    config.THEODDS_NAMES_PATH.write_text(json.dumps({"names": {"Weird Name": 100}}))
    m = names.Matcher({100: {"display": "Home Uni Hawks", "location": "Home Uni",
                             "mascot": "Hawks", "short": "Home", "abbrev": "HU"},
                       200: {"display": "Away State Bears", "location": "Away State",
                             "mascot": "Bears", "short": "Away", "abbrev": "AW"}})
    assert m.match("Weird Name") == (100, "crosswalk")
    assert m.match("Home Uni Hawks")[0] == 100
    assert m.match("Away St Bears")[0] == 200          # "St" -> "State"
    tid, how = m.match("Home Uni Hawkz")               # one typo
    assert tid == 100 and how.startswith("fuzzy")
    assert m.match("Totally Different College")[0] is None
    assert "Totally Different College" in m.unmatched


# ------------------------------------------------------------ line matching

def test_consensus_is_the_median_across_books(feeds, d1):
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200)]
    feeds["odds"] = [odds_game("Home Uni Hawks", "Away State Bears",
                               {"a": (-3.0, 3.0), "b": (-4.0, 4.0),
                                "c": (-6.0, 6.0)})]
    s = slate.build(TODAY, verbose=False)
    g = s["games"][0]
    assert g.line_home == pytest.approx(-4.0)          # median, not the mean (-4.33)
    assert g.book == "consensus(3)" and g.books == ["a", "b", "c"]


def test_a_single_book_is_named(feeds, d1):
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200)]
    feeds["odds"] = [odds_game("Home Uni Hawks", "Away State Bears",
                               {"draftkings": (-2.5, 2.5)})]
    g = slate.build(TODAY, verbose=False)["games"][0]
    assert g.book == "draftkings" and g.line_home == pytest.approx(-2.5)


def test_reversed_orientation_flips_the_spread(feeds, d1):
    """The odds feed's host is not trusted: ESPN's is, and the number follows."""
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200,
                                  neutral=True)]
    feeds["odds"] = [odds_game("Away State Bears", "Home Uni Hawks",
                               {"a": (6.5, -6.5)})]       # away listed as host
    s = slate.build(TODAY, verbose=False)
    assert s["games"][0].line_home == pytest.approx(-6.5)
    assert s["odds"]["flipped"] == 1


def test_an_unknown_pairing_is_not_forced_onto_a_game(feeds, d1):
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200)]
    feeds["odds"] = [odds_game("Elsewhere Tech Rams", "Nowhere Poly Owls",
                               {"a": (-1.0, 1.0)})]
    s = slate.build(TODAY, verbose=False)
    assert s["games"][0].line_home is None
    assert s["odds"]["matched"] == 0 and s["odds"]["unmatched_name"] == 1


def test_a_later_date_is_not_matched_against_today(feeds, d1):
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200)]
    feeds["odds"] = [odds_game("Home Uni Hawks", "Away State Bears",
                               {"a": (-3.0, 3.0)},
                               commence="2026-12-20T23:00:00Z")]
    s = slate.build(TODAY, verbose=False)
    assert s["games"][0].line_home is None
    assert s["odds"]["off_date"] == 1


# ------------------------------------------------------------ candidates

def test_candidate_filters(feeds, d1):
    """Lined, D1-vs-D1, not tipped, |spread| <= 14."""
    feeds["events"] = [
        espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200),       # ok
        espn_event(2, "Home Uni Hawks", "Away State Bears", 100, 200,
                   state="in"),                                             # tipped
        espn_event(3, "Home Uni Hawks", "Away State Bears", 100, 200),       # unlined
        espn_event(4, "Home Uni Hawks", "Non D1 Saints", 100, 999),          # not D1
        espn_event(5, "Home Uni Hawks", "Away State Bears", 100, 200),       # too big
    ]
    feeds["odds"] = []
    s = slate.build(TODAY, verbose=False)
    by_id = {g.game_id: g for g in s["games"]}
    by_id[1].line_home, by_id[1].book = -3.0, "a"
    by_id[2].line_home, by_id[2].book = -3.0, "a"
    by_id[4].line_home, by_id[4].book = -3.0, "a"
    by_id[5].line_home, by_id[5].book = -14.5, "a"
    assert [g.game_id for g in s["games"] if g.is_candidate()] == [1]
    assert by_id[5].is_candidate(buffer=20.0) is True     # the buffer is a parameter
    assert s["slate_size"] == 5


def test_ranks_neutral_and_conference_come_through(feeds, d1):
    feeds["events"] = [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200,
                                  neutral=True, rank_home=3)]
    feeds["odds"] = []
    g = slate.build(TODAY, verbose=False)["games"][0]
    assert g.neutral is True
    assert g.home["rank"] == 3 and g.away["rank"] is None
    assert g.home["conf"] == "ACC" and g.away["conf"] == "Big Ten"
    assert g.tip_et.startswith("2026-12-12T18:00")        # 23:00Z -> 18:00 ET


def test_an_empty_scoreboard_is_a_hard_failure(feeds, d1):
    feeds["events"] = []
    with pytest.raises(slate.NoSlate):
        slate.build(TODAY, verbose=False)


def test_no_api_key_means_no_lines_not_a_crash(monkeypatch, d1):
    """`THEODDS_API_KEY` unset: the slate still builds, with nothing priced."""
    monkeypatch.setattr(config, "odds_api_key", lambda: None)
    monkeypatch.setattr(slate, "espn_scoreboard", lambda day, refresh=True: {
        "events": [espn_event(1, "Home Uni Hawks", "Away State Bears", 100, 200)]})
    s = slate.build(TODAY, verbose=False)
    assert s["candidates"] == [] and s["slate_size"] == 1
