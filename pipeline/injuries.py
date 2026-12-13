"""Nightly injury/availability desk.

One headless Claude Code invocation per night covers the whole candidate slate, searches
the web for today-relevant availability news, and returns the ``docs/CONTRACT.md``
injuries shape::

    [{"game_id": 401756123,
      "reports": [{"team_id": 153, "player": "J. Smith", "status": "out",
                   "note": "one line with source + date"}]}]

The single public seam is :func:`fetch_injury_reports`.  It returns ``None`` on *any*
failure -- missing CLI, non-zero exit, timeout, unparseable envelope, schema-invalid
payload after one retry -- so the caller can degrade to proxy-only availability.

Auth comes from the environment and is never read or logged here: locally the user's
``claude login`` session, in CI the ``CLAUDE_CODE_OAUTH_TOKEN`` secret exported by the
workflow.  Nothing in this module touches that variable.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable

__all__ = ["fetch_injury_reports"]

# --------------------------------------------------------------------------- config

PROMPT_PATH = Path(__file__).with_name("injury_prompt.md")

STATUSES = frozenset(
    {"out", "doubtful", "questionable", "probable", "available", "no_report"}
)

#: Leagues whose availability news is most reliably covered -- these games are searched
#: first when the slate is larger than ``max_games``.
MAJOR_CONFERENCES = frozenset(
    {
        "acc", "atlantic coast", "big east", "big ten", "big 10", "big twelve",
        "big 12", "sec", "southeastern",
        # ESPN numeric conference ids for the same leagues
        "2", "4", "7", "8", "23",
    }
)

#: Web searches the prompt asks for per team; two teams per game.
SEARCHES_PER_TEAM = 2

#: Turn budget.  Measured live (see docs/reports/injuries.md): a 3-game / 6-team run that
#: searched *and* fetched spent 19 turns, uncomfortably close to a cap of 20.  Searches
#: batch in parallel so turns grow sublinearly with the slate, but fetch rounds are
#: sequential, so the budget needs real headroom.
TURNS_BASE = 10
TURNS_PER_GAME = 6
TURNS_CEILING = 100

#: Fuzzy roster match acceptance threshold for ``difflib.SequenceMatcher``.
NAME_MATCH_THRESHOLD = 0.82

_SUFFIXES = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"})


def _log(msg: str) -> None:
    print(f"[injuries] {msg}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ candidate triage


def _is_major(conf: Any) -> bool:
    return str(conf or "").strip().lower() in MAJOR_CONFERENCES


def _tip_key(cand: dict) -> str:
    # ISO-8601 strings sort chronologically as long as the offset is uniform, which it is
    # for a single night's slate; a missing tip sorts last.
    return str(cand.get("tip_et") or "9999")


def select_candidates(candidates: Iterable[dict], max_games: int) -> list[dict]:
    """Highest-value games first: any major-conference team, then earliest tip."""
    cands = [c for c in candidates if c.get("game_id") is not None]
    cands.sort(
        key=lambda c: (
            0
            if _is_major((c.get("home") or {}).get("conference"))
            or _is_major((c.get("away") or {}).get("conference"))
            else 1,
            _tip_key(c),
        )
    )
    return cands[: max(max_games, 0)]


def _max_turns(n_games: int) -> int:
    return min(TURNS_CEILING, TURNS_BASE + TURNS_PER_GAME * max(n_games, 1))


# -------------------------------------------------------------------- prompt rendering


def _render_team(side: str, team: dict) -> str:
    rows = []
    for r in team.get("roster") or []:
        name = r.get("player") or r.get("name")
        if not name:
            continue
        mpg = r.get("mpg")
        mpg_s = f"{float(mpg):.1f}" if isinstance(mpg, (int, float)) else "?"
        played = r.get("played_last_game")
        played_s = (
            "played last game"
            if played
            else ("DID NOT play last game" if played is False else "last game unknown")
        )
        rows.append(f"    - {name} — {mpg_s} mpg, {played_s}")
    conf = team.get("conference") or "unknown conference"
    head = f"  {side} — {team.get('name')} (team_id {team.get('team_id')}, {conf}):"
    return "\n".join([head, *(rows or ["    - (roster unavailable)"])])


def _render_games_block(candidates: list[dict]) -> str:
    chunks = []
    for c in candidates:
        chunks.append(
            "\n".join(
                [
                    f"### game_id {c['game_id']} — tip {c.get('tip_et', 'unknown')}",
                    _render_team("AWAY", c.get("away") or {}),
                    _render_team("HOME", c.get("home") or {}),
                ]
            )
        )
    return "\n\n".join(chunks)


def build_prompt(candidates: list[dict], date_et: str) -> str:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    n_games = len(candidates)
    return template.format(
        date=date_et,
        n_games=n_games,
        games_block=_render_games_block(candidates),
        searches_per_team=SEARCHES_PER_TEAM,
        max_searches=SEARCHES_PER_TEAM * 2 * n_games,
    )


# ------------------------------------------------------------------------ CLI plumbing


def _claude_bin() -> str | None:
    exe = shutil.which("claude")
    if not exe:
        _log("claude CLI not found on PATH — degrading to proxy-only")
        return None
    try:
        out = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f"claude --version failed ({exc!r}) — degrading to proxy-only")
        return None
    if out.returncode != 0:
        _log(f"claude --version exited {out.returncode} — degrading to proxy-only")
        return None
    _log(f"claude CLI {out.stdout.strip()}")
    return exe


def _run_claude(
    exe: str, prompt: str, *, model: str, timeout_s: int, max_turns: int
) -> dict | None:
    """Run one headless invocation; return the parsed CLI JSON envelope."""
    cmd = [
        exe,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "json",
        "--allowedTools",
        "WebSearch,WebFetch",
        # Defence in depth.  This run reads attacker-controllable web pages, so it must not
        # be able to touch the filesystem or the shell even if a page tries to talk it into
        # doing so.  Blocking Agent also stops it delegating fetches to subagents, which
        # measurably wasted turns and latency in the live calibration run.
        "--disallowedTools",
        "Agent,Task,Bash,Write,Edit,NotebookEdit,Read,Glob,Grep",
        "--max-turns",
        str(max_turns),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            # Inherit the environment so CLAUDE_CODE_OAUTH_TOKEN / the local login reach
            # the CLI.  We never read the value ourselves.
            env=os.environ.copy(),
        )
    except subprocess.TimeoutExpired:
        _log(f"claude invocation exceeded the {timeout_s}s wall timeout")
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f"claude invocation failed to start: {exc!r}")
        return None

    if proc.returncode != 0:
        # stderr can echo nothing sensitive, but keep it short regardless.
        tail = (proc.stderr or "").strip().splitlines()[-1:] or [""]
        _log(f"claude exited {proc.returncode}: {tail[0][:200]}")
        return None

    try:
        env = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        _log(f"could not parse the CLI JSON envelope: {exc}")
        return None
    if not isinstance(env, dict):
        _log("CLI envelope was not a JSON object")
        return None
    if env.get("is_error"):
        _log(f"CLI reported an error: subtype={env.get('subtype')}")
        return None
    return env


def _envelope_text(env: dict) -> str | None:
    """The final assistant text lives in the envelope's ``result`` field."""
    text = env.get("result")
    if isinstance(text, str) and text.strip():
        return text
    _log(f"envelope carried no usable result (subtype={env.get('subtype')})")
    return None


_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def extract_json_block(text: str) -> Any | None:
    """Pull the strict-JSON payload out of the model's final text.

    Prefers the LAST fenced block (the model may quote the schema earlier), falls back to
    the outermost brace span when the model forgot the fence.
    """
    candidates = [m.group(1).strip() for m in _FENCE_RE.finditer(text or "")]
    stripped = (text or "").strip()
    if not candidates and stripped.startswith("{"):
        candidates = [stripped]
    elif not candidates:
        start, end = stripped.find("{"), stripped.rfind("}")
        if 0 <= start < end:
            candidates = [stripped[start : end + 1]]

    for blob in reversed(candidates):
        try:
            return json.loads(blob)
        except json.JSONDecodeError:
            continue
    return None


# -------------------------------------------------------------------- schema checking


def validate_payload(payload: Any, allowed_game_ids: set[int]) -> list[str]:
    """Return a list of human-readable schema problems; empty means valid."""
    errs: list[str] = []
    if not isinstance(payload, dict):
        return ["top level must be a JSON object with a 'games' array"]
    games = payload.get("games")
    if not isinstance(games, list):
        return ["'games' must be an array"]
    if not games:
        errs.append("'games' was empty; it must contain one entry per game given")
    seen: set[int] = set()
    for i, g in enumerate(games):
        where = f"games[{i}]"
        if not isinstance(g, dict):
            errs.append(f"{where} must be an object")
            continue
        gid = g.get("game_id")
        try:
            gid_int = int(gid)
        except (TypeError, ValueError):
            errs.append(f"{where}.game_id must be an integer, got {gid!r}")
            continue
        if allowed_game_ids and gid_int not in allowed_game_ids:
            errs.append(f"{where}.game_id {gid_int} was not one of the games given")
        if gid_int in seen:
            errs.append(f"{where}.game_id {gid_int} appears more than once")
        seen.add(gid_int)
        reports = g.get("reports")
        if not isinstance(reports, list):
            errs.append(f"{where}.reports must be an array (use [] when nothing found)")
            continue
        for j, r in enumerate(reports):
            rw = f"{where}.reports[{j}]"
            if not isinstance(r, dict):
                errs.append(f"{rw} must be an object")
                continue
            try:
                int(r.get("team_id"))
            except (TypeError, ValueError):
                errs.append(f"{rw}.team_id must be an integer")
            if not isinstance(r.get("player"), str) or not r["player"].strip():
                errs.append(f"{rw}.player must be a non-empty string")
            status = r.get("status")
            if status not in STATUSES:
                errs.append(
                    f"{rw}.status must be one of {sorted(STATUSES - {'no_report'})}, "
                    f"got {status!r}"
                )
            note = r.get("note")
            if not isinstance(note, str) or not note.strip():
                errs.append(f"{rw}.note must be a non-empty string naming source + date")
            elif len(note.split()) > 15:
                errs.append(f"{rw}.note is longer than 15 words")
    missing = allowed_game_ids - seen
    if missing:
        errs.append(
            f"missing entries for game_id(s) {sorted(missing)}; include every game "
            "with an empty reports array when nothing was found"
        )
    return errs


# ------------------------------------------------------------------- name reconciling


def normalize_name(name: str) -> str:
    """Lowercase, drop punctuation and generational suffixes, collapse whitespace."""
    s = re.sub(r"[^\w\s]", " ", (name or "").lower())
    parts = [p for p in s.split() if p]
    while parts and parts[-1] in _SUFFIXES:
        parts.pop()
    return " ".join(parts)


def _initial_form(norm: str) -> tuple[str, str] | None:
    """('j', 'smith') for a normalized name, so 'J. Smith' can meet 'Jonathan Smith'."""
    parts = norm.split()
    if len(parts) < 2:
        return None
    return parts[0][:1], parts[-1]


def match_roster_name(reported: str, roster_names: Iterable[str]) -> str | None:
    """Resolve a model-reported name to the canonical roster spelling, or ``None``.

    Handles exact matches, generational-suffix drift ("Jon Smith Jr." vs "Jonathan
    Smith Jr."), initial forms ("J. Smith"), and general fuzz via ``difflib``.
    """
    names = [n for n in roster_names if n]
    if not names:
        return None
    target = normalize_name(reported)
    if not target:
        return None

    norm_map: dict[str, str] = {}
    for n in names:
        norm_map.setdefault(normalize_name(n), n)

    if target in norm_map:
        return norm_map[target]

    # Surname + first initial: unambiguous only when exactly one roster name fits.
    tform = _initial_form(target)
    if tform:
        hits = [
            orig
            for norm, orig in norm_map.items()
            if _initial_form(norm) == tform
        ]
        if len(hits) == 1:
            return hits[0]

    # A single bare token ("Ratliff") is only usable when exactly one roster surname fits;
    # otherwise it is genuinely ambiguous and must be dropped rather than guessed.
    if len(target.split()) == 1:
        hits = [orig for norm, orig in norm_map.items() if target in norm.split()]
        return hits[0] if len(hits) == 1 else None

    scored: list[tuple[float, str]] = []
    for norm, orig in norm_map.items():
        score = difflib.SequenceMatcher(None, target, norm).ratio()
        # A shared surname is strong evidence; nudge those candidates up.
        if norm.split()[-1:] == target.split()[-1:]:
            score = max(score, 0.5 + 0.5 * score)
        scored.append((score, orig))

    scored.sort(key=lambda s: -s[0])
    if not scored or scored[0][0] < NAME_MATCH_THRESHOLD:
        return None
    # Two roster players this close to the reported name means we cannot tell them apart.
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None
    return scored[0][1]


# ----------------------------------------------------------------------- coercion


def _team_index(cand: dict) -> dict[int, dict]:
    idx: dict[int, dict] = {}
    for side in ("home", "away"):
        team = cand.get(side) or {}
        try:
            idx[int(team.get("team_id"))] = team
        except (TypeError, ValueError):
            continue
    return idx


def _roster_names(team: dict) -> list[str]:
    return [
        r.get("player") or r.get("name")
        for r in (team.get("roster") or [])
        if (r.get("player") or r.get("name"))
    ]


def coerce_payload(payload: dict, candidates: list[dict]) -> tuple[list[dict], int]:
    """Validated payload -> contract shape, with names snapped to the roster.

    Rows whose player cannot be matched inside the game's two rosters are dropped with a
    stderr warning.  Returns ``(reports, dropped_count)``.
    """
    by_id = {int(c["game_id"]): c for c in candidates}
    out: list[dict] = []
    dropped = 0

    for g in payload.get("games", []):
        gid = int(g["game_id"])
        cand = by_id.get(gid)
        if cand is None:
            continue
        teams = _team_index(cand)
        all_names = [n for t in teams.values() for n in _roster_names(t)]
        rows: list[dict] = []
        seen: set[tuple[int, str]] = set()

        for r in g.get("reports", []):
            try:
                team_id = int(r["team_id"])
            except (TypeError, ValueError):
                team_id = None
            reported = str(r.get("player", ""))

            # Prefer the named team's roster; fall back to the whole game.
            team_known = team_id in teams
            pool = _roster_names(teams[team_id]) if team_known else all_names
            canonical = match_roster_name(reported, pool)
            if canonical is None and team_known:
                canonical = match_roster_name(reported, all_names)
                if canonical is not None:
                    # The model mislabelled the team; repair team_id from the roster.
                    for tid, t in teams.items():
                        if canonical in _roster_names(t):
                            team_id = tid
                            break
            if canonical is None:
                dropped += 1
                _log(
                    f"game {gid}: dropped unmatched player {reported!r} "
                    f"(status={r.get('status')!r})"
                )
                continue
            if team_id is None:
                dropped += 1
                _log(f"game {gid}: dropped {reported!r} — no resolvable team_id")
                continue

            key = (team_id, canonical)
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "team_id": team_id,
                    "player": canonical,
                    "status": r["status"],
                    "note": " ".join(str(r.get("note", "")).split()),
                }
            )
        out.append({"game_id": gid, "reports": rows})

    return out, dropped


# --------------------------------------------------------------------------- the seam


def _today_et() -> str:
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    except Exception:  # pragma: no cover - zoneinfo is stdlib on 3.9+
        from datetime import date

        return date.today().isoformat()


_RETRY_PREAMBLE = (
    "Your previous output failed validation and was rejected. The problems were:\n"
    "{errors}\n\n"
    "Do not repeat the mistake. You may reuse what you already know; re-search only if "
    "you must. Reply with ONLY the fenced JSON block described below.\n\n"
    "---\n\n"
)


def fetch_injury_reports(
    candidates: list[dict],
    *,
    model: str = "claude-sonnet-5",
    timeout_s: int = 900,
    max_games: int = 12,
    date_et: str | None = None,
) -> list[dict] | None:
    """Check injury/availability news for ``candidates`` via one headless Claude run.

    ``candidates`` carries, per game: ``game_id``, ``tip_et``, and ``home``/``away`` dicts
    with ``team_id``, ``name``, ``conference`` and a ``roster`` list of
    ``{player, mpg, played_last_game}``.

    Returns the ``docs/CONTRACT.md`` injuries shape -- one entry per covered game, whose
    ``reports`` array may be empty -- or ``None`` on any failure, in which case the caller
    should fall back to proxy-only availability.
    """
    if not candidates:
        _log("no candidate games — nothing to check")
        return []

    exe = _claude_bin()
    if exe is None:
        return None

    selected = select_candidates(candidates, max_games)
    if not selected:
        _log("no candidate games survived selection")
        return []
    dropped_games = len(candidates) - len(selected)
    if dropped_games:
        _log(f"slate trimmed to {len(selected)} games ({dropped_games} not checked)")

    date_s = date_et or _today_et()
    allowed = {int(c["game_id"]) for c in selected}
    max_turns = _max_turns(len(selected))
    base_prompt = build_prompt(selected, date_s)

    started = time.monotonic()
    prompt = base_prompt
    errors: list[str] = []

    for attempt in (1, 2):
        env = _run_claude(
            exe, prompt, model=model, timeout_s=timeout_s, max_turns=max_turns
        )
        if env is None:
            return None
        text = _envelope_text(env)
        if text is None:
            return None

        # NOTE: usage.server_tool_use.web_search_requests counts only *server-side* search.
        # Claude Code's WebSearch is a client-side tool, so that counter stays 0 even on a
        # run that searched a dozen times.  num_turns is the metric that actually moves.
        _log(
            f"attempt {attempt}: {env.get('num_turns')} of {max_turns} turns, "
            f"{(env.get('duration_ms') or 0) / 1000:.0f}s, "
            f"cost ${float(env.get('total_cost_usd') or 0):.2f}"
        )

        payload = extract_json_block(text)
        if payload is None:
            errors = ["the final message contained no parseable JSON block"]
        else:
            errors = validate_payload(payload, allowed)

        if not errors:
            reports, dropped_players = coerce_payload(payload, selected)
            elapsed = time.monotonic() - started
            n_players = sum(len(g["reports"]) for g in reports)
            _log(
                f"done: {len(reports)} games covered, {n_players} players reported, "
                f"{dropped_players} dropped, max_turns={max_turns}, "
                f"elapsed {elapsed:.0f}s"
            )
            return reports

        _log(f"attempt {attempt} failed validation: {errors[0]}")
        if attempt == 2:
            break
        detail = "\n".join(f"- {e}" for e in errors[:8])
        prompt = _RETRY_PREAMBLE.format(errors=detail) + base_prompt

    _log(
        f"giving up after 2 attempts ({time.monotonic() - started:.0f}s) — "
        "caller should degrade to proxy-only"
    )
    return None
