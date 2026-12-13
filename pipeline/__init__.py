"""Model Edge nightly pipeline.

Producer side of `docs/CONTRACT.md`: build today's men's D1 slate, fit the
cbb-rapm core-3 models as of today, apply the availability rules and the
precommitted bet rule, and write `site/data/`.

Modules
-------
``config``        paths, env resolution, the ET clock, `sys.path` wiring to cbb-rapm
``http``          tiny caching/throttled HTTP client (never writes into cbb-rapm)
``names``         team-name normalisation and The Odds API -> ESPN matching
``lake``          the mini data lake (sportsdataverse parquet) + a leak-safe Store
``slate``         today's slate: ESPN scoreboard x The Odds API consensus spread
``models``        live core-3 (bayes, effridge, elo), production-fit as of today
``availability``  the CONTRACT.md availability rules, verbatim
``bets``          the precommitted bet rule, the day JSON, and grading
``injuries``      **not owned here** - narrow seam, see `availability.fetch_reports`
``run_nightly``   the orchestrator CLI
"""
from __future__ import annotations

__all__ = ["config"]
