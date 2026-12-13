"""Team-name matching: The Odds API names -> ESPN team ids.

The Odds API ships display names like ``"North Carolina Tar Heels"`` or
``"Arkansas St Red Wolves"``; ESPN's scoreboard carries ``displayName``,
``location`` and ``name`` (the mascot) for every competitor on the day. Matching
one onto the other is a three-stage ladder, strongest first:

1. **The crosswalk.** `pipeline/data/theodds_teams.json` is a trimmed snapshot of
   the ``theodds`` rows of cbb-rapm's verified crosswalk
   (`data/mbb/raw/crosswalk/teams.parquet`, built by `hoops.crosswalk`), i.e.
   names a human has already signed off on. Refresh it with
   ``python -m pipeline.names refresh``.
2. **Normalised exact match** against an index built from *the day's own
   scoreboard* - `displayName`, `location + mascot`, `location`,
   `shortDisplayName`, `abbreviation`. Restricting the candidate set to the
   teams actually playing that day is what makes this nearly exhaustive: on the
   2026-12-12 slate stages 1+2 matched 60 of 60 names.
3. **Fuzzy fallback** - `difflib` ratio over the normalised strings, accepted
   only above `FUZZ_MIN` and only when the runner-up is clearly worse. Anything
   that falls through is reported, never guessed.

Normalisation folds case and punctuation, expands ``&`` and the handful of
abbreviations the two feeds disagree on (``st`` -> ``state``, ``univ`` ->
``university``, ``csu`` -> ``cal state``, ...), and drops noise words.
"""
from __future__ import annotations

import difflib
import json
import re

from . import config

#: minimum difflib ratio for a fuzzy accept
FUZZ_MIN = 0.86
#: the runner-up must be at least this much worse, or the match is ambiguous
FUZZ_GAP = 0.04

#: token rewrites applied after punctuation folding. Keys are whole tokens.
_TOKENS = {
    "st": "state",          # "Arkansas St" -> "Arkansas State"  (never "St John's":
                            # the apostrophe form normalises to "st johns" whose
                            # ESPN side is "st johns" too, and both sides rewrite
                            # identically, so the pair still matches)
    "ste": "state",
    "univ": "university",
    "u": "university",
    "intl": "international",
    "fla": "florida",
    "la": "louisiana",
    "so": "southern",
    "no": "northern",
    "cent": "central",
    "mich": "michigan",
    "car": "carolina",
    "ky": "kentucky",
    "tenn": "tennessee",
    "miss": "mississippi",
    "ill": "illinois",
}

#: multi-word rewrites, applied to the normalised string before tokenising
_PHRASES = (
    ("csu ", "cal state "),
    ("cs ", "cal state "),
    ("ut ", "texas "),
    ("uc ", "california "),
    ("n ", "north "),
    ("s ", "south "),
    ("e ", "east "),
    ("w ", "west "),
)

#: words that carry no identity and only get in the way of a ratio comparison
_NOISE = {"the", "of", "at"}


def normalise(s: str) -> str:
    """Fold a team name to a comparison key."""
    if not s:
        return ""
    t = str(s).lower().replace("&", " and ").replace("'", "")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    t = " ".join(t.split())
    for pre, rep in _PHRASES:
        if t.startswith(pre):
            t = rep + t[len(pre):]
            break
    toks = [_TOKENS.get(w, w) for w in t.split() if w not in _NOISE]
    return " ".join(toks)


# ---------------------------------------------------------------- crosswalk

def load_crosswalk() -> dict[str, int]:
    """`{theodds display name -> espn_team_id}` from the committed snapshot."""
    p = config.THEODDS_NAMES_PATH
    if not p.exists():
        return {}
    raw = json.loads(p.read_text())
    return {str(k): int(v) for k, v in raw.get("names", raw).items()}


def refresh_crosswalk() -> int:
    """Rebuild the snapshot from cbb-rapm's verified crosswalk. Read-only there."""
    import pandas as pd
    src = config.cbb_rapm_path() / "data" / "mbb" / "raw" / "crosswalk" / "teams.parquet"
    if not src.exists():
        raise FileNotFoundError(f"{src} not found - build it in cbb-rapm first")
    cw = pd.read_parquet(src, columns=["source", "source_name", "espn_team_id"])
    cw = cw[(cw["source"] == "theodds") & cw["espn_team_id"].notna()
            & cw["source_name"].notna()]
    names = {str(n): int(i) for n, i in zip(cw["source_name"], cw["espn_team_id"])}
    config.PKG_DATA.mkdir(parents=True, exist_ok=True)
    config.THEODDS_NAMES_PATH.write_text(
        json.dumps({"source": "cbb-rapm data/mbb/raw/crosswalk/teams.parquet "
                              "(source == 'theodds')",
                    "names": dict(sorted(names.items()))}, indent=1) + "\n")
    return len(names)


# ---------------------------------------------------------------- matcher

class Matcher:
    """Resolve odds-feed team names against one day's ESPN competitors.

    `teams` is `{espn_team_id: {"display": ..., "location": ..., "mascot": ...,
    "short": ..., "abbrev": ...}}` - whatever `slate.espn_slate` collected.
    """

    def __init__(self, teams: dict[int, dict]):
        self.teams = teams
        self.crosswalk = load_crosswalk()
        self.index: dict[str, int] = {}
        for tid, t in teams.items():
            cands = [t.get("display"),
                     f"{t.get('location') or ''} {t.get('mascot') or ''}".strip(),
                     t.get("location"), t.get("short"), t.get("abbrev")]
            for c in cands:
                k = normalise(c or "")
                if k:
                    self.index.setdefault(k, int(tid))
        self.unmatched: list[str] = []

    def match(self, name: str) -> tuple[int | None, str]:
        """`(espn_team_id, how)` for one odds-feed name; `(None, "none")` on failure."""
        tid = self.crosswalk.get(name)
        if tid is not None and tid in self.teams:
            return tid, "crosswalk"
        key = normalise(name)
        if key in self.index:
            return self.index[key], "exact"
        # the crosswalk may know a team that is on the slate under a stale id
        if tid is not None:
            return tid, "crosswalk_offslate"
        keys = list(self.index)
        if keys:
            scored = sorted(((difflib.SequenceMatcher(None, key, k).ratio(), k)
                             for k in keys), reverse=True)
            best, second = scored[0], (scored[1] if len(scored) > 1 else (0.0, ""))
            if best[0] >= FUZZ_MIN and best[0] - second[0] >= FUZZ_GAP:
                return self.index[best[1]], f"fuzzy:{best[0]:.2f}"
        self.unmatched.append(name)
        return None, "none"


def main() -> None:   # pragma: no cover - maintenance helper
    import argparse
    ap = argparse.ArgumentParser(prog="pipeline.names")
    ap.add_argument("cmd", choices=["refresh"])
    ap.parse_args()
    n = refresh_crosswalk()
    print(f"[names] wrote {config.THEODDS_NAMES_PATH} ({n} names)")


if __name__ == "__main__":   # pragma: no cover
    main()
