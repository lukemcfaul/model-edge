# Model Edge

Nightly college basketball best bets, produced automatically from the [cbb-rapm](https://github.com/lukemcfaul/cbb-rapm) model stack. Live at **https://lukemcfaul.github.io/model-edge/**.

Every morning (8:30a ET) a GitHub Action:
1. Pulls today's D1 slate (ESPN) and current spreads (The Odds API).
2. Fits the live "core-3" models (bayes · effridge · elo) walk-forward on fresh data.
3. Runs the **Sonnet injury desk** — a headless Claude agent that searches the web for availability news on candidate games — then applies the availability rules (injury report wins; otherwise a >20 mpg player who missed the last game is presumed out; questionable = whatever he did last game).
4. Applies the precommitted bet rule from the backtest study: availability-adjusted model gap ≥ 3, |spread| ≤ 12, availability signal agreeing by ≥ 0.5.
5. Grades yesterday's bets and publishes the site.

**Integrity note**: the backtest behind the rule (61.9% ATS on 466 walk-forward bets) used perfect hindsight availability. The live record on this site — real pregame information only — is the actual test. Paper trading, not betting advice.

## Repo map
- `pipeline/` — slate, models, injuries (Sonnet), availability rules, bet emission + grading. `python -m pipeline.run_nightly`
- `site/` — static site (no build step), deployed to Pages; data under `site/data/`
- `docs/CONTRACT.md` — the JSON contracts between pipeline and site

Secrets: `THEODDS_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` (absent → proxy-only injuries).

🤖 Built and operated with [Claude Code](https://claude.com/claude-code)
