"""Paths, environment, the ET clock, and the bridge into the cbb-rapm model stack.

Everything else in `pipeline/` imports its paths from here, so there is exactly
one place that knows where the model stack and the data live.

Environment
-----------
``CBB_RAPM_PATH``   the sibling model-stack repo. Default ``../cbb-rapm``
                    relative to this repo's root. Its ``src/`` is put on
                    ``sys.path`` by `add_model_stack()`; **the repo is read-only**
                    and nothing here ever writes into it.
``MODEL_EDGE_DATA`` where the mini data lake and the HTTP cache live.
                    Default ``<repo>/.data``.
``THEODDS_API_KEY`` The Odds API key. Read from the process environment, then
                    ``<repo>/.env``, then ``$CBB_RAPM_PATH/.env``.

Dates are **Eastern** throughout, because that is the date an ESPN scoreboard
day is keyed on and the date the contract's day files are named for.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

ROOT = Path(__file__).resolve().parents[1]

#: committed, trimmed artefacts that ship with the pipeline (small, diffable)
PKG_DATA = Path(__file__).resolve().parent / "data"
PLAYER_IMPACT_PATH = PKG_DATA / "player_impact.parquet"
THEODDS_NAMES_PATH = PKG_DATA / "theodds_teams.json"

#: seasons the production fit is built on. 2023 is the earliest season with a
#: usable CBBD-era lake; five seasons is enough for the models' own carryover
#: regressions (bayes `trans_pairs`, effridge `preseason_seasons`, elo's anchor).
FIT_SEASONS = (2023, 2024, 2025, 2026, 2027)

#: the in-progress season; `season_of(today)` is the authority at runtime
CURRENT_SEASON = 2027

USER_AGENT = "model-edge/1.0 (+https://github.com/lukemcfaul/model-edge)"


# ---------------------------------------------------------------- env

def _load_env_file(path: Path) -> None:
    """`KEY=VALUE` lines into `os.environ`, never overriding what is already set."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip())


def cbb_rapm_path() -> Path:
    """The model-stack repo: `$CBB_RAPM_PATH`, else `../cbb-rapm`."""
    env = os.environ.get("CBB_RAPM_PATH", "").strip()
    return Path(env).expanduser().resolve() if env else (ROOT.parent / "cbb-rapm").resolve()


def load_env() -> None:
    """Populate `os.environ` from this repo's `.env`, then the model stack's."""
    _load_env_file(ROOT / ".env")
    _load_env_file(cbb_rapm_path() / ".env")


def site_data() -> Path:
    """Where the contract's JSON lives (`$MODEL_EDGE_SITE`, else `site/data`).

    The override exists so a test or a smoke run can exercise the day files and
    the ledger without writing into the published `site/`.
    """
    env = os.environ.get("MODEL_EDGE_SITE", "").strip()
    return Path(env).expanduser().resolve() if env else (ROOT / "site" / "data")


def days_dir() -> Path:
    return site_data() / "days"


def index_path() -> Path:
    return site_data() / "index.json"


def ledger_path() -> Path:
    return site_data() / "ledger.json"


def data_dir() -> Path:
    """Where the mini lake and the HTTP cache live (`$MODEL_EDGE_DATA`, else `.data`)."""
    env = os.environ.get("MODEL_EDGE_DATA", "").strip()
    d = Path(env).expanduser().resolve() if env else (ROOT / ".data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def raw_dir() -> Path:
    """The mini lake's `raw/` - the same layout `hoops.exp.games`/`Store` expect."""
    d = data_dir() / "raw"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exp_dir() -> Path:
    """Where derived tables (the mini game table) are cached."""
    d = data_dir() / "exp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cache_dir() -> Path:
    """HTTP response cache. Deliberately *not* cbb-rapm's `data/raw/<source>/`."""
    d = data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def odds_api_key() -> str | None:
    """The Odds API key, or None. Never logged."""
    load_env()
    k = os.environ.get("THEODDS_API_KEY", "").strip()
    return k or None


# ---------------------------------------------------------------- model stack

_ADDED = False


def add_model_stack() -> Path:
    """Put `$CBB_RAPM_PATH/src` on `sys.path` and return the repo path.

    Raises `FileNotFoundError` with an actionable message when the sibling repo
    is not where we were told to look - without the model stack there is no
    core-3 and the run is a hard failure.
    """
    global _ADDED
    p = cbb_rapm_path()
    src = p / "src"
    if not (src / "hoops").is_dir():
        raise FileNotFoundError(
            f"cbb-rapm model stack not found at {src} - set CBB_RAPM_PATH to the "
            "sibling repo checkout (it is read-only; nothing is written there)")
    if not _ADDED:
        sys.path.insert(0, str(src))
        _ADDED = True
    return p


# ---------------------------------------------------------------- the clock

def today_et() -> date:
    """Today's date in Eastern time - the date an ESPN scoreboard day is keyed on."""
    return datetime.now(ET).date()


def now_et() -> datetime:
    return datetime.now(ET)


def parse_date(s: str | date | None) -> date:
    """`YYYY-MM-DD` (or a date) -> date; None -> today ET."""
    if s is None:
        return today_et()
    if isinstance(s, date) and not isinstance(s, datetime):
        return s
    if isinstance(s, datetime):
        return s.date()
    return date.fromisoformat(str(s)[:10])


def season_of(d: date) -> int:
    """Season N = the (N-1)-N season: July onward belongs to N = year + 1."""
    return d.year + 1 if d.month >= 7 else d.year
