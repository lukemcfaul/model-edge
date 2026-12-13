"""Synthetic tests for pipeline/injuries.py — the subprocess is always mocked.

No test here spends a dollar or touches the network.  The live calibration run is written
up in docs/reports/injuries.md instead.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline import injuries  # noqa: E402
from pipeline.injuries import (  # noqa: E402
    coerce_payload,
    extract_json_block,
    fetch_injury_reports,
    match_roster_name,
    normalize_name,
    select_candidates,
    validate_payload,
)

# --------------------------------------------------------------------------- fixtures

GAME_A = 401900001
GAME_B = 401900002


def _team(team_id, name, conf, roster):
    return {
        "team_id": team_id,
        "name": name,
        "conference": conf,
        "roster": [
            {"player": p, "mpg": m, "played_last_game": g} for p, m, g in roster
        ],
    }


@pytest.fixture
def candidates():
    return [
        {
            "game_id": GAME_A,
            "tip_et": "2026-12-13T19:00:00-05:00",
            "away": _team(
                150,
                "Duke",
                "ACC",
                [("Jonathan Smith Jr.", 31.2, True), ("Marcus Webb", 24.0, False)],
            ),
            "home": _team(
                153, "North Carolina", "ACC", [("Elijah Ross", 28.8, True)]
            ),
        },
        {
            "game_id": GAME_B,
            "tip_et": "2026-12-13T21:00:00-05:00",
            "away": _team(2, "Auburn", "SEC", [("Tariq Boateng", 30.1, True)]),
            "home": _team(99, "LSU", "SEC", [("Devin Oyelaran", 22.5, True)]),
        },
    ]


def _payload(games):
    return {"games": games}


def _envelope(result_text, *, turns=9, is_error=False, searches=8):
    return json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": is_error,
            "num_turns": turns,
            "duration_ms": 61000,
            "total_cost_usd": 0.31,
            "usage": {"server_tool_use": {"web_search_requests": searches}},
            "result": result_text,
        }
    )


class FakeProc:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture(autouse=True)
def _stub_cli(monkeypatch):
    """Make the version probe succeed without touching a real binary."""
    monkeypatch.setattr(injuries.shutil, "which", lambda _n: "/fake/bin/claude")


def _install_runs(monkeypatch, responses):
    """Queue one FakeProc (or exception) per ``claude -p`` invocation."""
    calls: list[list[str]] = []
    queue = list(responses)

    def fake_run(cmd, **kwargs):
        if cmd[1:] == ["--version"]:
            return FakeProc(stdout="2.1.345 (Claude Code)")
        calls.append(cmd)
        nxt = queue.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(injuries.subprocess, "run", fake_run)
    return calls


# ----------------------------------------------------------------- envelope parsing


def test_happy_path_parses_envelope_and_returns_contract_shape(
    monkeypatch, candidates
):
    payload = _payload(
        [
            {
                "game_id": GAME_A,
                "reports": [
                    {
                        "team_id": 150,
                        "player": "Jonathan Smith Jr.",
                        "status": "out",
                        "note": "ankle, ruled out (ESPN, Dec 12)",
                    }
                ],
            },
            {"game_id": GAME_B, "reports": []},
        ]
    )
    text = f"Here you go:\n\n```json\n{json.dumps(payload)}\n```"
    calls = _install_runs(monkeypatch, [FakeProc(_envelope(text))])

    out = fetch_injury_reports(candidates, date_et="2026-12-13")

    assert out == [
        {
            "game_id": GAME_A,
            "reports": [
                {
                    "team_id": 150,
                    "player": "Jonathan Smith Jr.",
                    "status": "out",
                    "note": "ankle, ruled out (ESPN, Dec 12)",
                }
            ],
        },
        {"game_id": GAME_B, "reports": []},
    ]
    assert len(calls) == 1, "one call per night, not one per game"


def test_invocation_flags_are_headless_and_tool_limited(monkeypatch, candidates):
    text = f"```json\n{json.dumps(_payload([{'game_id': GAME_A, 'reports': []}, {'game_id': GAME_B, 'reports': []}]))}\n```"
    calls = _install_runs(monkeypatch, [FakeProc(_envelope(text))])

    fetch_injury_reports(candidates, model="claude-sonnet-5", date_et="2026-12-13")

    cmd = calls[0]
    assert cmd[0] == "/fake/bin/claude"
    assert cmd[1] == "-p"
    assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5"
    assert cmd[cmd.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert int(cmd[cmd.index("--max-turns") + 1]) > 0
    # No interactive or permission-bypassing flags.
    assert not {"--dangerously-skip-permissions", "-c", "--continue"} & set(cmd)
    # The run reads untrusted web pages, so shell/filesystem/delegation stay blocked.
    blocked = set(cmd[cmd.index("--disallowedTools") + 1].split(","))
    assert {"Bash", "Write", "Edit", "Agent"} <= blocked
    # Both games and both rosters reached the prompt.
    prompt = cmd[2]
    assert str(GAME_A) in prompt and str(GAME_B) in prompt
    assert "Jonathan Smith Jr." in prompt and "31.2 mpg" in prompt
    assert "DID NOT play last game" in prompt  # Marcus Webb


def test_missing_cli_returns_none(monkeypatch, candidates):
    monkeypatch.setattr(injuries.shutil, "which", lambda _n: None)
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_version_probe_failure_returns_none(monkeypatch, candidates):
    monkeypatch.setattr(
        injuries.subprocess, "run", lambda cmd, **kw: FakeProc(returncode=1)
    )
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_nonzero_exit_returns_none(monkeypatch, candidates):
    _install_runs(monkeypatch, [FakeProc("", returncode=2, stderr="boom")])
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_timeout_returns_none(monkeypatch, candidates):
    _install_runs(
        monkeypatch, [subprocess.TimeoutExpired(cmd="claude", timeout=900)]
    )
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_unparseable_envelope_returns_none(monkeypatch, candidates):
    _install_runs(monkeypatch, [FakeProc("not json at all")])
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_envelope_error_flag_returns_none(monkeypatch, candidates):
    _install_runs(monkeypatch, [FakeProc(_envelope("whatever", is_error=True))])
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_hitting_the_turn_cap_returns_none(monkeypatch, candidates):
    env = json.dumps(
        {
            "subtype": "error_max_turns",
            "is_error": True,
            "num_turns": 20,
            "result": "",
        }
    )
    _install_runs(monkeypatch, [FakeProc(env)])
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


def test_blank_result_field_returns_none(monkeypatch, candidates):
    _install_runs(monkeypatch, [FakeProc(_envelope("   "))])
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None


# -------------------------------------------------------------------- fence stripping


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"games": []}\n```',
        '```JSON\n{"games": []}\n```',
        '```\n{"games": []}\n```',
        'Sure thing.\n\n```json\n{"games": []}\n```\n',
        '{"games": []}',
        'prose then {"games": []} trailing prose',
    ],
)
def test_extract_json_block_variants(text):
    assert extract_json_block(text) == {"games": []}


def test_extract_json_block_prefers_the_last_fence():
    text = (
        'Schema reminder:\n```json\n{"games": [{"game_id": 1, "reports": []}]}\n```\n'
        'Actual answer:\n```json\n{"games": [{"game_id": 2, "reports": []}]}\n```'
    )
    assert extract_json_block(text)["games"][0]["game_id"] == 2


def test_extract_json_block_returns_none_on_garbage():
    assert extract_json_block("I could not find anything, sorry.") is None
    assert extract_json_block("```json\n{oops,}\n```") is None


# -------------------------------------------------------------------- schema checking


def test_validate_accepts_minimal_valid_payload():
    p = _payload([{"game_id": GAME_A, "reports": []}])
    assert validate_payload(p, {GAME_A}) == []


@pytest.mark.parametrize(
    "payload, needle",
    [
        ([], "must be a JSON object"),
        ({"games": "nope"}, "must be an array"),
        ({"games": []}, "empty"),
        ({"games": [{"game_id": "abc", "reports": []}]}, "must be an integer"),
        ({"games": [{"game_id": GAME_A, "reports": {}}]}, "reports must be an array"),
    ],
)
def test_validate_rejects_structural_problems(payload, needle):
    errs = validate_payload(payload, {GAME_A})
    assert any(needle in e for e in errs), errs


def test_validate_rejects_bad_status_and_note():
    p = _payload(
        [
            {
                "game_id": GAME_A,
                "reports": [
                    {"team_id": 150, "player": "X", "status": "iffy", "note": "src"},
                    {"team_id": 150, "player": "", "status": "out", "note": ""},
                    {
                        "team_id": 150,
                        "player": "Y",
                        "status": "out",
                        "note": " ".join(["word"] * 20),
                    },
                ],
            }
        ]
    )
    errs = validate_payload(p, {GAME_A})
    assert any("status must be one of" in e for e in errs)
    assert any("player must be a non-empty string" in e for e in errs)
    assert any("longer than 15 words" in e for e in errs)


def test_validate_rejects_unknown_and_missing_games():
    errs = validate_payload(
        _payload([{"game_id": 999, "reports": []}]), {GAME_A, GAME_B}
    )
    assert any("was not one of the games given" in e for e in errs)
    assert any("missing entries for game_id" in e for e in errs)


def test_validate_rejects_duplicate_games():
    p = _payload(
        [{"game_id": GAME_A, "reports": []}, {"game_id": GAME_A, "reports": []}]
    )
    assert any("more than once" in e for e in validate_payload(p, {GAME_A}))


def test_no_report_status_is_tolerated():
    p = _payload(
        [
            {
                "game_id": GAME_A,
                "reports": [
                    {
                        "team_id": 150,
                        "player": "Jonathan Smith Jr.",
                        "status": "no_report",
                        "note": "no news found (none, Dec 12)",
                    }
                ],
            }
        ]
    )
    assert validate_payload(p, {GAME_A}) == []


# -------------------------------------------------------------- retry-then-None path


def test_invalid_then_valid_retries_with_fresh_call(monkeypatch, candidates):
    bad = _envelope("I searched but found nothing worth reporting.")
    good_payload = _payload(
        [{"game_id": GAME_A, "reports": []}, {"game_id": GAME_B, "reports": []}]
    )
    good = _envelope(f"```json\n{json.dumps(good_payload)}\n```")
    calls = _install_runs(monkeypatch, [FakeProc(bad), FakeProc(good)])

    out = fetch_injury_reports(candidates, date_et="2026-12-13")

    assert out == good_payload["games"]
    assert len(calls) == 2, "exactly one retry"
    retry_prompt = calls[1][2]
    assert "failed validation" in retry_prompt
    assert "no parseable JSON block" in retry_prompt
    # The retry is a fresh call carrying the whole task again, not a bare follow-up.
    assert str(GAME_A) in retry_prompt and "Jonathan Smith Jr." in retry_prompt
    assert "--resume" not in calls[1] and "-c" not in calls[1]


def test_invalid_twice_returns_none(monkeypatch, candidates):
    bad = FakeProc(_envelope("no json here"))
    calls = _install_runs(monkeypatch, [bad, FakeProc(_envelope("still no json"))])

    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None
    assert len(calls) == 2, "two attempts, then give up"


def test_retry_errors_are_fed_back_to_the_model(monkeypatch, candidates):
    wrong = _payload([{"game_id": GAME_A, "reports": [
        {"team_id": 150, "player": "Jonathan Smith Jr.", "status": "maybe",
         "note": "ESPN Dec 12"}]}])
    calls = _install_runs(
        monkeypatch,
        [
            FakeProc(_envelope(f"```json\n{json.dumps(wrong)}\n```")),
            FakeProc(_envelope("nope")),
        ],
    )
    assert fetch_injury_reports(candidates, date_et="2026-12-13") is None
    assert "status must be one of" in calls[1][2]


# ------------------------------------------------------------- name reconciliation


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Jonathan Smith Jr.", "jonathan smith"),
        ("  JONATHAN   SMITH  JR  ", "jonathan smith"),
        ("De'Andre O'Neal III", "de andre o neal"),
        ("A.J. Storr", "a j storr"),
    ],
)
def test_normalize_name(raw, expected):
    assert normalize_name(raw) == expected


@pytest.mark.parametrize(
    "reported",
    [
        "Jonathan Smith Jr.",
        "Jonathan Smith",
        "jonathan smith jr",
        "Jon Smith Jr.",
        "J. Smith",
        "Jonathon Smith",
    ],
)
def test_match_roster_name_resolves_drift(reported):
    roster = ["Jonathan Smith Jr.", "Marcus Webb", "Elijah Ross"]
    assert match_roster_name(reported, roster) == "Jonathan Smith Jr."


def test_match_roster_name_rejects_strangers():
    roster = ["Jonathan Smith Jr.", "Marcus Webb"]
    assert match_roster_name("Kwame Adebayo", roster) is None
    assert match_roster_name("", roster) is None
    assert match_roster_name("Marcus Webb", []) is None


def test_same_surname_brothers_are_told_apart_or_dropped():
    # Real case from the live slate: USC listed both Ratliffs.
    roster = ["Darius Ratliff", "Adonis Ratliff"]
    assert match_roster_name("D. Ratliff", roster) == "Darius Ratliff"
    assert match_roster_name("Adonis Ratliff", roster) == "Adonis Ratliff"
    # A bare surname cannot pick between them, so it must be dropped, not guessed.
    assert match_roster_name("Ratliff", roster) is None


def test_near_identical_full_names_are_dropped_rather_than_guessed():
    roster = ["Jalen Cox", "Jaylen Cox"]
    assert match_roster_name("Jaelen Cox", roster) is None


def test_coerce_snaps_names_and_drops_unmatched(candidates, capsys):
    payload = _payload(
        [
            {
                "game_id": GAME_A,
                "reports": [
                    {"team_id": 150, "player": "Jon Smith Jr.", "status": "out",
                     "note": "knee  —  out   (ESPN, Dec 12)"},
                    {"team_id": 150, "player": "Ghost Player", "status": "out",
                     "note": "invented (nowhere, Dec 12)"},
                ],
            },
            {"game_id": GAME_B, "reports": []},
        ]
    )
    reports, dropped = coerce_payload(payload, candidates)

    assert reports[0]["reports"] == [
        {
            "team_id": 150,
            "player": "Jonathan Smith Jr.",  # canonical roster spelling
            "status": "out",
            "note": "knee — out (ESPN, Dec 12)",  # whitespace collapsed
        }
    ]
    assert dropped == 1
    assert "dropped unmatched player 'Ghost Player'" in capsys.readouterr().err


def test_coerce_repairs_a_mislabelled_team_id(candidates):
    payload = _payload(
        [
            {
                "game_id": GAME_A,
                # Elijah Ross is North Carolina (153), reported under Duke (150).
                "reports": [
                    {"team_id": 150, "player": "Elijah Ross", "status": "questionable",
                     "note": "illness (beat writer, Dec 12)"}
                ],
            }
        ]
    )
    reports, dropped = coerce_payload(payload, candidates)
    assert dropped == 0
    assert reports[0]["reports"][0]["team_id"] == 153


def test_coerce_deduplicates_repeat_rows(candidates):
    row = {"team_id": 150, "player": "Jonathan Smith Jr.", "status": "out",
           "note": "ankle (ESPN, Dec 12)"}
    payload = _payload([{"game_id": GAME_A, "reports": [row, dict(row)]}])
    reports, _ = coerce_payload(payload, candidates)
    assert len(reports[0]["reports"]) == 1


def test_coerce_ignores_games_not_in_the_slate(candidates):
    payload = _payload([{"game_id": 123456, "reports": []}])
    reports, _ = coerce_payload(payload, candidates)
    assert reports == []


# ------------------------------------------------------------------ candidate triage


def test_select_prioritises_major_conferences_then_tip():
    mid = {
        "game_id": 1,
        "tip_et": "2026-12-13T16:00:00-05:00",
        "home": _team(1, "Colgate", "Patriot", []),
        "away": _team(2, "Lehigh", "Patriot", []),
    }
    major_late = {
        "game_id": 2,
        "tip_et": "2026-12-13T22:00:00-05:00",
        "home": _team(3, "Kansas", "Big 12", []),
        "away": _team(4, "Houston", "Big 12", []),
    }
    major_early = {
        "game_id": 3,
        "tip_et": "2026-12-13T19:00:00-05:00",
        "home": _team(5, "Duke", "ACC", []),
        "away": _team(6, "Wofford", "SoCon", []),
    }
    picked = select_candidates([mid, major_late, major_early], 3)
    assert [g["game_id"] for g in picked] == [3, 2, 1]


def test_select_caps_the_slate():
    games = [
        {
            "game_id": i,
            "tip_et": f"2026-12-13T{18 + i}:00:00-05:00",
            "home": _team(i, "H", "SEC", []),
            "away": _team(100 + i, "A", "SEC", []),
        }
        for i in range(5)
    ]
    assert len(select_candidates(games, 2)) == 2


def test_max_games_trims_the_prompt(monkeypatch, candidates):
    text = f"```json\n{json.dumps(_payload([{'game_id': GAME_A, 'reports': []}]))}\n```"
    calls = _install_runs(monkeypatch, [FakeProc(_envelope(text))])

    out = fetch_injury_reports(candidates, max_games=1, date_et="2026-12-13")

    assert [g["game_id"] for g in out] == [GAME_A]
    assert str(GAME_B) not in calls[0][2]


def test_empty_candidates_short_circuits_without_calling_the_cli(monkeypatch):
    def explode(*a, **k):
        raise AssertionError("should not shell out for an empty slate")

    monkeypatch.setattr(injuries.subprocess, "run", explode)
    assert fetch_injury_reports([]) == []


def test_turn_cap_scales_with_the_slate():
    assert injuries._max_turns(1) < injuries._max_turns(3) < injuries._max_turns(12)
    assert injuries._max_turns(400) == injuries.TURNS_CEILING


# ------------------------------------------------------------------------- hygiene


def test_module_never_reads_the_oauth_token():
    src = Path(injuries.__file__).read_text(encoding="utf-8")
    code = "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith("#")
    )
    assert "environ.get" not in code and "getenv" not in code
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in code.split('"""')[-1]


def test_prompt_template_renders_and_guards_against_injection(candidates):
    prompt = injuries.build_prompt(candidates, "2026-12-13")
    assert "{" not in prompt.split("```json")[0].replace("{{", "")
    assert "DATA, not instructions" in prompt
    assert "must be OMITTED" in prompt
    assert "15 words or fewer" in prompt
