# The nightly pipeline — `pipeline/`

Producer side of `docs/CONTRACT.md`: today's men's D1 slate, the cbb-rapm core-3
fitted as of this morning, the contract's availability rules, the precommitted
bet rule, and `site/data/`.

Owned files: everything under `pipeline/` **except `injuries.py` and
`injury_prompt.md`** (another agent's — see `docs/reports/injuries.md`), plus
`tests/` (except `test_injuries.py`), `requirements.txt`, this report, and the
`site/data/` run output.

```bash
python -m pipeline.run_nightly [--date YYYY-MM-DD] [--proxy-only] [--skip-grade]
python -m pytest tests/ -q                     # 63 synthetic tests, no network
```

---

## 1. Module map

| module | lines | what it owns |
|---|---|---|
| `config.py` | 181 | paths, `.env`, the ET clock, `sys.path` into `$CBB_RAPM_PATH/src` |
| `http.py` | 92 | caching + throttled client; **never** writes into the cbb-rapm repo |
| `names.py` | 177 | The Odds API → ESPN name matching; the committed crosswalk snapshot |
| `lake.py` | 293 | the mini data lake and a leak-safe `Store` over it |
| `slate.py` | 346 | ESPN scoreboard × The Odds API consensus spread; candidate shortlist |
| `models.py` | 183 | the live core-3, production-fit as of the date |
| `availability.py` | 654 | the contract's rules, the two adjustment terms, the injuries seam |
| `bets.py` | 337 | the precommitted rule, the day file, the index, grading |
| `run_nightly.py` | 160 | the orchestrator and its exit codes |
| `data/player_impact.parquet` | 370 kB | trimmed `ratings_box` snapshot (14,202 rows) |
| `data/theodds_teams.json` | 6 kB | 194 verified odds-feed team names → ESPN ids |

### Data flow

```
ESPN /scoreboard?dates=&groups=50  ─┐
                                    ├─ slate.build ──► candidates (lined, D1×D1,
The Odds API /odds spreads  ────────┘                   pre-tip, |spread| ≤ 14)
                                                              │
sportsdataverse releases ──► lake.ensure ──► Store(now=today) │
   (schedule/team_box/player_box/rosters, 2023-27)        │    │
                                                          ▼    ▼
                                            models.predict(bayes, effridge, elo)
player_box + rosters ──► availability.evaluate ◄── injuries.fetch_injury_reports
                                    │                     (or None → proxy_only)
                                    ▼
                          bets.select ──► site/data/days/<date>.json
                                          site/data/index.json
  previous day + ESPN finals ──► bets.grade ──► site/data/ledger.json
```

### The core-3 are imported, not reimplemented

`models.py` imports `hoops.exp.models.{bayes,effridge,elo}` with their tuned
`HP`/`P`/`PARAMS` untouched and drives them through
`hoops.exp.store.Store`. Production changes exactly two things:

* **the clock** is today rather than a Monday window start. Every `Store`
  accessor still serves rows strictly before it and still raises `AsOfError`
  past it, so the harness's leakage rules hold verbatim — with a *tighter* clock
  than the bake-off's, which is what a live run legitimately has.
* **the frame** is tonight's slate rendered in `hoops.exp.games.PREGAME_COLS`.
  `rest_home`/`rest_away` are rebuilt with `games.py`'s own semantics: days since
  that team's previous **completed** game of the season counted from *every*
  game including guarantee games, capped at 10, NaN before its first.

Early-season teams need no special handling and get none — that is what each
model's preseason prior is for (`bayes` shrinks to a learned transition
regression at `k_att = 8` pseudo-games, `effridge` anchors its ridge at
`prior_games = 6`, `elo` resets to its anchor regression and widens `K` by
`1 + 1.6 e^(-gp/6)`).

### The mini lake, and the one fidelity fork

`lake.ensure()` downloads the sportsdataverse ESPN extracts for seasons
**2023–2027** into `$MODEL_EDGE_DATA/raw` (default `./.data`, **32 MB**) in the
layout `hoops.exp.games`/`Store` expect, then builds the game table
(**24,609 D1-vs-D1 games**) into `$MODEL_EDGE_DATA/exp/games.parquet`. `pbp` is
deliberately not fetched: 40–90 MB a season and no core-3 model reads it.

When `$CBB_RAPM_PATH/data/mbb/raw` exists, seven auxiliary directories
(`crosswalk recruiting cbbd espn_api torvik ratings lines`) are **symlinked**
into the mini lake — read-only, no copy, nothing written to that repo. They
carry the preseason feed (On3/247 recruiting, the transfer portal, preseason AP)
and Torvik's end-of-season ratings that the models' season-to-season priors use.

Without them the pipeline still runs — this is tested, not assumed:

| | overlay | standalone |
|---|---|---|
| `Store.preseason()` | all 15 columns populated | `ret_min_share` only; recruiting/portal/AP NaN |
| `bayes` conference layer | 33 conferences from `torvik_sked` | one pooled conference |
| `effridge` Torvik prior (`torvik_w = 0.40`) | applied | skipped via its own `try/except` |
| `spread_close` in the game table | 93–99 % | 0 % *(unused: no core-3 model reads the market)* |
| games priced | 11/11 | 10/10 |
| **mean \|Δ core-3 margin\|** | — | **0.76 pts** on the four common cards |

0.76 points against a 3-point threshold is material, so which mode a run used is
recorded in the day file at `meta.lake.mode`. `MODEL_EDGE_NO_OVERLAY=1` forces
standalone. **A shallow `git clone` of cbb-rapm gets standalone**, because that
repo gitignores its lake — see §5.

---

## 2. The availability rules and the two terms

`availability.py` encodes `CONTRACT.md` §"Availability rules" verbatim:

1. report `out`/`doubtful` → OUT; `questionable` → OUT **iff** he did not play
   the team's previous game; `probable`/`available` → AVAILABLE.
2. no report (or `no_report`, or an unrecognised status) → OUT **iff** season
   `mpg > 20` AND he did not play the team's previous game.

Rule 1 claims the players the desk named; rule 2 then runs over *everyone else*,
so a reported `probable` is not re-judged while a 25-mpg man nobody mentioned is
still caught. "Played the previous game" is `minutes > 0` in the team's most
recent completed game — a player with no row at all did not play it, since ESPN
lists the whole dressed roster. `mpg` is season minutes / **appearances**.

**Net absent minute share** follows `hoops.exp.foresight`, which is what −5.94
was fitted against: `trailing_min_share` = the player's minutes over the team's
last ≤ 8 completed games ÷ all players' minutes over those same games; a
"rotation player" needs `share ≥ 0.10` over `≥ 3` appearances in that window.
A sub-rotation absence therefore contributes **zero**, and so does a player who
has been out long enough for the 8-game window to forget him — both by
construction, because that is the coefficient's calibration. `net_abs_share =
home − away`, so positive means the home side is the shorthanded one.

**Player impact** is the one place this is a *reimplementation* rather than a
port. cbb-rapm's `player_delta` is `pbox_fore − pbox_blind`: the same player-box
model run twice, with and without the out list. The contract asks instead for a
`ratings_box`-derived term, so:

```
team_delta   = 5 · (69/100) · Σ_out  w_i · (replacement − net_impact_i)
player_delta = team_delta_home − team_delta_away
```

`net_impact` is per-100-possessions **per floor slot**, so a rotation averaging
+1.0 a slot is a +5-per-100 team (hence the 5); `69/100` converts per-100 to one
game's margin. The vacated minutes go to a **replacement** rated at the
snapshot's 10th percentile (currently **−3.11**) rather than being redistributed
to the stars — the conservative reading. An unrated player (freshman, newcomer)
is treated as league average, 0.0. The snapshot is the latest `asof` row per
`(season, athlete_id)` for seasons 2024–2027 above 10 mpg, 14,202 rows / 370 kB,
rebuilt with `python -m pipeline.availability impact`.

Then, with cbb-rapm's published constants (`SCALAR_SLOPE`, `PLAYER_W`,
reproduced and pinned by a test):

```
availability_term = −5.94 · net_abs_share + 0.170 · player_delta
```

`strategy.md` §6.1 says −5.94 over-corrects by roughly 30 % on 2015+ data and
that "the gate, not the addend, carries the result". The constants ship as
published anyway: the rule was pre-committed with them.

### The injuries seam

```python
from pipeline.injuries import fetch_injury_reports
reports = fetch_injury_reports(candidates, date_et="2026-12-12")
```

`availability.desk_candidates(games, team_season)` builds `candidates`:
`{game_id, tip_et, home/away: {team_id, name, conference, roster}}` where
`roster` is the **full** active roster (from `rosters_<season>.parquet` unioned
with everyone who has a box row), each player carrying `mpg` and
`played_last_game`. Full, not trimmed: the desk's own rule forbids reporting a
player absent from the roster it was handed. It costs the rules nothing — a
roster-only player has `mpg = 0` and can never trip rule 2 alone.

Ordering is the caller's job and it is load-bearing, because the desk checks at
most `max_games = 12` of whatever it is handed, in order: **major conference
first, then smallest |spread|**.

`availability.fetch_reports` swallows everything — a missing module, an import
error, a signature mismatch, an exception, a `None` — and returns `None`, which
makes the night `injury_mode = "proxy_only"`. A game present with an **empty**
`reports` array means "searched, found nothing"; a game *absent* from the result
was never checked. Both are scored under rule 2 alone; the difference is
recorded in `GameAvailability.checked` and surfaces as
`meta.availability.report_checked`.

---

## 3. The bet rule

```
line_m = −line_home                                  the market's implied home margin
model  = mean(bayes, effridge, elo) + availability_term     → "model_margin_home"
edge   = model − line_m                                     → sign picks the side

BET one flat unit at −110 IFF
  (1) |edge|   ≥ 3.0
  (2) |line_m| ≤ 12.0
  (3) |availability_term| ≥ 0.5  AND  sign(term) == sign(edge)
  (4) lined, D1-vs-D1, not yet tipped          (enforced in slate.py)
```

All thresholds inclusive. A failing candidate is published as a **near miss**
when `|edge| ≥ 2.0`, with `failed` listing every filter it tripped
(`"edge<3"`, `"spread>12"`, `"gate"`); candidates with no edge at all are counted
in `meta.selection.failed_no_edge` but not listed.

> **One contract discrepancy, resolved in favour of the formula.** `CONTRACT.md`'s
> worked example has `line_home: -3.5`, `model_margin_home: 1.2`, `edge: 4.7` —
> which is `model − line_home`, not the `model − (−line_home)` its own comment and
> `strategy.md` §8.1 specify (that gives −2.3, an away bet). Its `side_label`
> likewise hands a home favourite a plus number. `line_m = −spread_close` is what
> the −5.94/0.170 coefficients and the 3-point threshold were fitted against, so
> the **formula** is implemented and the example's arithmetic is not. Worth a
> correction in `CONTRACT.md`.

`side_label` is the bet side's own team and its own number — home at
`line_home = -4.0` is `"Home U -4"`, the away side of the same game is
`"Away U +4"`, a pick'em is `"PK"`.

**Grading.** `bets.grade(day)` re-reads that day's file, pulls ESPN's finals, and
folds them into `ledger.json`. The home side's ATS result is
`(final_home − final_away) + line_home`; positive covers, zero is a push, the
away side is its negative. −110 flat: **win +0.909, loss −1.0, push 0.0**,
`pending` until ESPN marks the game complete. Append-only on `(date, game_id)`:
a pending row updates in place, a settled row is never rewritten, and `record` /
`by_season` are recomputed from the rows so a re-run cannot double-count.

### Expected volume

`strategy.md` §8 measures this rule at **58 bets a season** over ~5,700 games —
roughly **one bet every other day**. A night with zero bets is the modal night,
not a failure, and `run_nightly` exits 0 for it.

---

## 4. The real run — 2026-12-12 (ET)

`python -m pipeline.run_nightly --proxy-only`, executed at 19:50 ET against the
live slate. Output: `site/data/days/2026-12-12.json`, `site/data/index.json`,
`site/data/ledger.json`.

| | |
|---|---|
| `slate_size` | **102** ESPN men's D1 events on the ET date |
| of those, pre-tip at run time | 15 (68 final, 19 in progress — a 19:50 ET run, not a morning one) |
| lined by The Odds API | 29 |
| **`candidates`** | **11** (lined, D1-vs-D1, pre-tip, \|spread\| ≤ 14) |
| players OUT | 9, all `source = "proxy"` (rule 2; `--proxy-only`) |
| clearing the 0.5-pt gate | 2 |
| **bets** | **0** |
| **near misses** | **6** |
| `injury_mode` | `proxy_only` |
| runtime | **3.5 s warm**, **9.3 s cold** (empty `.data`, full download) |

Odds matching: 44 games in the payload, **29 of today's 30 matched** (the 30th
carried no spread outcome), 2 re-oriented against ESPN's home/away, **0 of
today's team names unresolved** — all 58 resolved through the committed
crosswalk. Consensus taken across 7–9 books per game. One credit spent (the free tier
allows 500 a month, so a nightly run uses about 6 % of it).

Core-3 fit: 24,609 games, seasons 2023–2027, `mode: overlay`, 366 rated teams,
33 conferences. `bayes` 0.7 s, `effridge` 0.2 s, `elo` 0.1 s; 11/11 priced by
all three.

### The night's board

| matchup | line | core-3 mean | avail | model | edge | failed |
|---|---:|---:|---:|---:|---:|---|
| Gonzaga @ Creighton | −1.5 | −4.95 | 0.00 | −4.95 | **−6.45** | gate |
| Santa Clara @ Murray St | −4.5 | −0.20 | 0.00 | −0.20 | −4.70 | gate |
| Sam Houston @ Nevada | −13.5 | 9.58 | +0.69 | 10.27 | −3.23 | spread>12, gate |
| SE Louisiana @ Hawai'i | −11.5 | 8.51 | 0.00 | 8.51 | −2.99 | edge<3, gate |
| S Illinois @ Little Rock | +3.5 | −5.74 | 0.00 | −5.74 | −2.24 | edge<3, gate |
| Yale @ Santa Barbara | −7.5 | 5.44 | 0.00 | 5.44 | −2.06 | edge<3, gate |

The gate is the binding filter, which is what `strategy.md` §5.2 predicts: the
agreement gate alone is worth +6.84 points of win rate and cuts volume to a
quarter. Nine of the eleven candidates had no qualifying absence at all, so no
term, so no bet however large the edge — Gonzaga at Creighton is a 6.5-point
disagreement with a 9-book consensus and is correctly declined.

### Three cards checked by hand

**(a) UCLA @ Washington, `line_home +9.0`** — from a second verification run on
2026-12-13, kept here because it is the only card of the two nights that passed
the gate and the spread ceiling. Washington's Tayshawn Comer (27.5 mpg) and
Wesley Yates III (22.0 mpg) both missed the previous game with no report, so
rule 2 rules both OUT. Comer's trailing share is 0.1281 over 7 window
appearances → a rotation player; Yates's is 0.0094 over 1 → not, contributing
zero.

```
net_abs_share = 0.128125 − 0           = +0.128125
scalar        = −5.94 × 0.128125       = −0.7611
player_delta  = 5 × 0.69 × 0.128125 × (−3.1144 − (−3.6628)) = +0.2424
term          = −0.7611 + 0.170×0.2424 = −0.7199      → file says −0.72 ✓
model         = −10.94 + (−0.72)       = −11.66       ✓
edge          = −11.66 − (−9.0)        =  −2.66       ✓  side = away (UCLA −9)
(1) |2.66| ≥ 3      → FAIL, by 0.34 points
(2) |−9.0| ≤ 12     → pass
(3) |−0.72| ≥ 0.5 and sign(−0.72) == sign(−2.66)  → pass
```

Note the player term came out **positive** while the minute-share term was
negative: `ratings_box` rates Comer (−3.66) *below* the replacement level
(−3.11), so the engine says losing him is marginally a gain. That is the honest
output of a per-slot rating for a 27-mpg player on a 4-win team, and the scalar
term (3× larger) still fades Washington.

**(b) Gonzaga @ Creighton, `line_home −1.5`** — `bayes −4.83 / effridge −4.00 /
elo −6.04`, mean **−4.955**. Neither roster had a rule-1 or rule-2 absence, so
`net_abs_share = 0`, `player_delta = 0`, `term = 0`. `edge = −4.955 − (+1.5) =
−6.455`: the largest disagreement of the night, away side. (1) and (2) pass,
(3) fails on magnitude. **No bet** — exactly the behaviour `strategy.md` §8.2
specifies ("if no injury information is available, there is no rule").

**(c) Sam Houston @ Nevada, `line_home −13.5`** — `bayes +10.91 / effridge +8.85
/ elo +8.98`, mean **+9.580**. Sam Houston's Justin Begg (26.8 mpg, share
0.1212, rotation) is OUT by rule 2, on the **away** side, so
`net_abs_share = −0.12125` and `scalar = +0.7202`; `player_delta = −0.1599`
(Begg is rated −3.50, below the −3.11 replacement, so the away side barely
suffers); `term = +0.693`. `model = +10.273`, `edge = 10.273 − 13.5 = −3.227`.
(1) passes. (2) **fails**: `|line_m| = 13.5 > 12` — the 14-point candidate buffer
let it into the shortlist to be labelled, which is its job. (3) **fails** too:
the term points at the home side (+0.69) while the edge points away.

### Grading, verified live

The day's own file carries no bets, so grading was exercised against real ESPN
finals in a throwaway `MODEL_EDGE_SITE` with three real completed 2026-12-12
games and hand-chosen numbers:

| game | final | line | expected | got |
|---|---|---:|---|---|
| Penn State @ Illinois | 115–63 (+52) | −48.0 | win | win, **+0.909** |
| Merrimack @ Michigan State | 83–55 (+28) | −32.0 | loss | loss, **−1.000** |
| St. John's @ Alabama | 90–83 (+7) | −7.0 | push | push, **0.000** |

Ledger `1-1-1`, `−0.091u`, `by_season {"2027": …}` — `0.909 − 1.000 = −0.091`. ✓
The published `site/data/ledger.json` was not touched and remains empty.

### Contract validation

The published `site/data/days/2026-12-12.json` was re-read and asserted against
`CONTRACT.md`: all seven top-level keys; every near-miss card carrying exactly
the twelve bet keys plus `failed`; `home`/`away` carrying exactly
`team_id, name, conf, rank`; every `injuries` entry carrying exactly
`team, player, mpg, status, source, note`. `index.json` is
`{"days": ["2026-12-12"]}`; `ledger.json` is the empty record.

Everything beyond the contract lives under a single `meta` key (slate and odds
diagnostics, lake mode, model timings, selection counts, API quota, runtime), so
a consumer that ignores it sees exactly the contract shape.

---

## 5. What the workflow must know

`.github/workflows/nightly.yml` already does the right things in the right
order. The notes that matter:

**Order** (unchanged): checkout → clone cbb-rapm → Python 3.12 → `pip install -r
requirements.txt` → restore the `.data` cache → install the Claude CLI (unless
`--proxy-only`) → `python -m pipeline.run_nightly` → commit `site/data` → Pages.
Grading is **step 1 inside** `run_nightly`, and it reads the previous day's file
out of the checkout, so the commit step is what makes the next night's grading
possible. Do not add a separate grading job.

**Environment**

| var | why |
|---|---|
| `THEODDS_API_KEY` | the only key the pipeline itself needs. 1 credit/night (500/mo free). Never logged, never in a cache key, stripped from any printed URL |
| `CBB_RAPM_PATH` | `../cbb-rapm`; its `src/` goes on `sys.path`. Read-only — nothing is ever written there |
| `MODEL_EDGE_DATA` | `.data`; the mini lake + the HTTP cache |
| `MODEL_EDGE_SITE` | optional; redirects `site/data` (tests and smoke runs use it) |
| `MODEL_EDGE_NO_OVERLAY` | optional; forces standalone lake mode |
| `CLAUDE_CODE_OAUTH_TOKEN` | the injury desk's, not this pipeline's; read only by `injuries.py` |

**Timing is not cosmetic.** A candidate must not have tipped, because The Odds
API serves *live* spreads for games in progress and a live number is not a
pregame price. The 13:30 UTC cron (08:30 ET) is correct; a run after about
18:00 ET loses most of the slate to tip-off — which is exactly what the
2026-12-12 run above shows (15 of 102 still pre-tip).

**Cache paths.** `path: .data` is right and covers both the lake *and*
`.data/cache/` (the HTTP responses). The odds cache key is the ET date, so a
cache restored from yesterday still spends today's one credit — correct — while
a same-day re-run spends none. `.data/exp/games.parquet` rebuilds automatically
(1.4 s) whenever a `schedule_*.parquet` is newer, so a partially stale cache is
safe. Cold, cacheless, the whole night is 9.3 s.

**Three files must be committed or CI silently degrades.**
`pipeline/data/player_impact.parquet` (370 kB) — without it the player-impact
term is identically zero; `pipeline/data/theodds_teams.json` (6 kB) — without it
line matching falls back to normalised/fuzzy only; and `requirements.txt`.

**CI runs in standalone lake mode.** `git clone --depth 1` of cbb-rapm brings
`src/` but **not** `data/mbb/raw/` or `data/mbb/exp/`, both gitignored there. So
the overlay is absent, `meta.lake.mode` reads `standalone`, and the core-3
margins differ from a local run by ~0.76 points on average (§1). Three options,
in order of preference: (a) accept it and treat local runs as advisory — the
committed `player_impact.parquet` already carries the one `data/mbb/exp`
artefact that matters; (b) publish the seven auxiliary directories as a release
asset on cbb-rapm and fetch them in the workflow; (c) run the nightly on a
self-hosted runner that has the lake. Whichever is chosen, `meta.lake.mode` in
the day file says which one actually happened.

**Tests are not run.** Add a step — `python -m pytest tests/ -q`, 0.4 s, no
network, no lake — before the pipeline step, or as a separate push-triggered
workflow. `pip install -r ../cbb-rapm/requirements.txt` is optional: this
repo's own `requirements.txt` covers everything the core-3 import touches.

**Exit codes.** 0 on a night with no bets (the modal night). 2 = no slate,
3 = the lake could not be prepared, 4 = no core-3 model priced anything. An
injuries failure is **not** a failure: it degrades to `proxy_only` and says so
in the day file. A grading failure is logged and the night continues.

---

## 6. Tests

`python -m pytest tests/ -q` — **63 tests owned here** (plus the injury desk's
own 55), all synthetic, no network and no data lake. `conftest.py` redirects
`MODEL_EDGE_DATA` and `MODEL_EDGE_SITE` into `tmp_path` and forces standalone
mode, so a test can write a day file and a ledger without touching `site/`.

| file | covers |
|---|---|
| `test_availability.py` (20) | all six contract cases, `no_report` falling through to rule 2, a report overriding the proxy for the same player, `J. Smith`/surname name forms, the trailing-share denominator and the rotation thresholds, the sub-rotation absence contributing zero, home−away sign, the published formula and its pinned constants, the one-sided-home-absence sign that cbb-rapm's own test pins, the seam degrading to `None`, `checked` vs not-checked, and the desk's full-roster + priority ordering |
| `test_bets.py` (26) | a qualifying bet, both sides and their labels, each filter failing individually (including inclusive boundaries at 12.0 and 0.5), the gate's same-direction requirement, zero availability never betting, the no-edge candidate being counted but unlisted, the unpriced game, `edge = model − (−line_home)` on a home dog, the day-file and index shapes against the contract, and eight `settle` cases including both push orientations — plus pending, idempotent re-grading, and late settlement |
| `test_slate.py` (11) | name normalisation across both feeds, the three-stage matcher ladder, median-not-mean consensus, the single-book label, reversed orientation flipping the spread, an unknown pairing not being forced onto a game, a later date not matching today, every candidate filter, ranks/neutral/conference/ET tip passthrough, the empty scoreboard raising `NoSlate`, and a missing API key yielding no lines rather than a crash |
| `test_models.py` (6) | `PREGAME_COLS` equality with `hoops.exp.games`, frame shape and flags, the 10-day rest cap, NaN before a team's first game, guarantee games counting while today's and later games do not, an uncompleted game not counting as rest |

---

## 7. Known limitations

1. **The player-impact term is an approximation of a different quantity.**
   cbb-rapm's `player_delta` is two full `pbox` runs differenced; this is a
   slot-weighted `ratings_box` reconstruction. The scale is comparable (both
   sub-point after the 0.170 weight) but they are not the same number, and a
   below-replacement rating can flip the term's sign against intuition (§4a).
2. **The `ratings_box` snapshot ages.** It is rebuilt only by
   `python -m pipeline.availability impact` against cbb-rapm. Its freshness is
   printed on every run and the date is in the file.
3. **A long-term absence fades to zero share.** An 8-game trailing window
   forgets a player who has been out a month, so he is listed OUT with
   `min_share ≈ 0` and moves nothing. That is `foresight`'s calibrated
   behaviour, inherited deliberately — but it means the proxy cannot see a
   season-ending injury as a *change*, only as a recent one.
4. **−5.94 is known to over-correct by ~30 % on 2015+ data** (`strategy.md`
   §6.1) and ships unchanged because the rule was pre-committed with it.
5. **Line matching is bounded by the committed crosswalk plus one day's ESPN
   names.** It resolved 58/58 of today's names, but a team the crosswalk does
   not know and whose ESPN spelling differs by more than one fuzzy step will be
   reported in `meta.slate.odds.unmatched` and silently left unlined. Refresh
   the snapshot with `python -m pipeline.names refresh` after a cbb-rapm
   crosswalk rebuild.
6. **Only `spreads` is pulled.** Totals would double the credit cost and the
   rule never bets them.
