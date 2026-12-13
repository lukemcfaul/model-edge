# The injury desk — `pipeline/injuries.py`

A nightly headless Claude Code invocation that checks injury and availability news for the
candidate games, and hands `availability.py` the `docs/CONTRACT.md` injuries shape.

Owned files: `pipeline/injuries.py`, `pipeline/injury_prompt.md`, `tests/test_injuries.py`,
this report.

---

## 1. The seam

```python
from pipeline.injuries import fetch_injury_reports

reports = fetch_injury_reports(
    candidates,                    # list[dict], see below
    model="claude-sonnet-5",       # default
    timeout_s=900,                 # wall clock, default
    max_games=12,                  # optional, default 12
    date_et=None,                  # optional, defaults to today in America/New_York
)
```

`candidates` — one dict per game:

```python
{"game_id": 401756123,
 "tip_et": "2026-12-13T19:00:00-05:00",
 "home": {"team_id": 153, "name": "North Carolina", "conference": "ACC",
          "roster": [{"player": "Jonathan Smith Jr.", "mpg": 31.2,
                      "played_last_game": True}, ...]},
 "away": {...}}
```

Returns the contract shape — **one entry per covered game**, `reports` possibly empty:

```python
[{"game_id": 401756123,
  "reports": [{"team_id": 153, "player": "Jonathan Smith Jr.", "status": "out",
               "note": "ankle sprain, ruled out (On3, Dec 12)"}]},
 {"game_id": 401756124, "reports": []}]
```

Returns `None` on **any** failure, so the caller degrades to proxy-only availability.

### Two things the caller must know

1. **An empty `reports` array means "searched, found nothing".** It is not an error. Per
   availability rule 2 the proxy takes over for every player not named.
2. **A game may be absent from the result entirely** when the slate exceeded `max_games`.
   A missing `game_id` was never checked, so treat all of its players as `no_report`.
   `fetch_injury_reports` logs the trim to stderr.

`max_games` prioritisation: any game with a major-conference team (ACC, Big East, Big Ten,
Big 12, SEC — matched by name or by ESPN conference id) sorts first, then earliest tip.

No import-time coupling: the module imports only the standard library and reads its prompt
template from `pipeline/injury_prompt.md` next to itself.

---

## 2. Invocation

```
claude -p <prompt>
  --model claude-sonnet-5
  --output-format json
  --allowedTools    "WebSearch,WebFetch"
  --disallowedTools "Agent,Task,Bash,Write,Edit,NotebookEdit,Read,Glob,Grep"
  --max-turns <computed>
```

One call per night covering the whole slate — never one per game.

- **Availability check.** `shutil.which("claude")` then `claude --version`; `None` if either
  fails, so a runner without the CLI degrades cleanly rather than crashing.
- **Auth is environmental and never touched by this module.** Locally the user's
  `claude login` session; in CI the `CLAUDE_CODE_OAUTH_TOKEN` secret. The module passes
  `os.environ.copy()` straight through and never reads, logs or echoes the value — there is
  a test (`test_module_never_reads_the_oauth_token`) that enforces this.
  **The workflow must export it.** `.github/workflows/` already does:

  ```yaml
  - name: Install Claude Code CLI
    run: npm install -g @anthropic-ai/claude-code
  - name: Run nightly pipeline
    env:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
  ```

- **`--disallowedTools` is a security control, not tidiness.** This run puts
  attacker-controllable web-page text into the model's context, so the run must not be able
  to reach the shell or the filesystem no matter what a page says. Blocking `Agent` also
  stops it delegating fetches to subagents, which measurably cost turns and latency (§4).

### Envelope

Verified live. `--output-format json` emits one JSON object; the fields that matter:

| field | use |
|---|---|
| `result` | the final assistant text — the fenced JSON payload lives here |
| `is_error`, `subtype` | failure detection (`error_max_turns`, etc.) |
| `num_turns` | turn-budget calibration |
| `duration_ms`, `total_cost_usd` | logging |

> **Trap:** `usage.server_tool_use.web_search_requests` counts only *server-side* search.
> Claude Code's `WebSearch` is a client-side tool, so this field reads **0** on a run that
> searched fourteen times. An earlier version of this module logged it and made the first
> live run look like it had never searched at all. Do not trust it; `num_turns` is the
> metric that actually moves.

### Payload extraction

The prompt demands a single fenced JSON block. `extract_json_block` takes the **last**
fenced block (the model sometimes quotes the schema before answering), falling back to a
bare `{...}` span. Then `json.loads`, then `validate_payload`, which checks: object with a
`games` array; integer `game_id` drawn from the slate, no duplicates, none missing;
`reports` an array; each row with an integer `team_id`, non-empty `player`, `status` in the
contract enum, and a non-empty `note` of ≤15 words.

On failure: **one** retry as a second fresh call (no `--resume`), prepending the concrete
validation errors to the original prompt. Still invalid → `None`.

### Roster-name reconciliation

The model returns the name a journalist wrote, which drifts from the roster spelling.
`match_roster_name` resolves against the two rosters of that game, in order:

1. exact match after normalisation (lowercase, punctuation stripped, generational suffixes
   `Jr/Sr/II/III/IV` dropped);
2. surname + first initial, accepted only when exactly one roster name fits
   (`"J. Smith"` → `"Jonathan Smith Jr."`);
3. `difflib.SequenceMatcher` ≥ 0.82, with a boost for a shared surname.

Ambiguity is dropped, never guessed: a bare surname matches only if one roster surname
fits, and a fuzzy winner is rejected when the runner-up is within 0.05 (so `"Jaelen Cox"`
against a roster holding both `Jalen Cox` and `Jaylen Cox` yields nothing). Unmatched rows
are dropped with a stderr warning — this is the main guard against the model reporting a
player who is not on the team. If the model files a player under the wrong `team_id` but
the name matches the other roster, the `team_id` is repaired.

---

## 3. Caps and logging

```python
max_turns = min(100, 10 + 6 * n_games)     # 3 games → 28,  12 games → 82
timeout_s = 900                            # wall clock, kills the subprocess
max_games = 12                             # bounds the whole night's spend
```

Searches batch in parallel so turns grow sublinearly with the slate; fetch rounds are
sequential, which is what the per-game term pays for. Live-measured rate was 17 turns for
3 games, so these constants carry ~60% headroom.

Everything logs to **stderr**, never the token:

```
[injuries] claude CLI 2.1.345 (Claude Code)
[injuries] attempt 1: 17 of 28 turns, 71s, cost $0.46
[injuries] done: 3 games covered, 0 players reported, 0 dropped, max_turns=28, elapsed 72s
```

---

## 4. Live test

Three real games off the genuine ESPN slate for **Sat 2026-12-13**, all major-conference,
with rosters, mpg and played-last-game derived from each team's last six real ESPN box
scores (mpg = minutes over those six games, so it is a recent-form average rather than a
true season mpg — the production caller will supply the real figure):

| game_id | matchup | tip ET |
|---|---|---|
| 401921136 | USC (Big Ten) @ Texas Tech (Big 12) | 14:00 |
| 401921705 | LSU (SEC) @ Houston (Big 12) | 15:30 |
| 401921890 | UCLA (Big Ten) @ Washington (Big Ten) | 20:00 |

Three real invocations were run. All three produced **valid JSON on the first attempt** —
the retry path has never been exercised live, only in tests.

| run | config | turns | elapsed | cost | searches | fetches | reported |
|---|---|---|---|---|---|---|---|
| 1 | initial prompt | 14 / 21 | 43 s | ~$0.95 | 12 | 0 | 0 |
| 2 | + fetch instructions | 19 / 20 | 95 s | $0.46 | 13 | 3 (via subagents) | 0 |
| 3 | + `--disallowedTools`, raised cap | **17 / 28** | **71 s** | **$0.46** | 14 | 1 (inline) | 0 |

### What the runs actually taught

**Run 1 — the model searched but never opened anything.** Twelve searches surfaced exactly
the right headlines (`"USC's Rodney Rice set for season-ending shoulder surgery"`,
`"AVAILABILITY REPORT: ... four names listed for LSU"`, `"Bruins could be without two key
starters"`) and it reported none of them, because snippets alone could not satisfy the
prompt's recency rule. Fix: an explicit step 2 telling it to fetch the promising results
and that snippets are not enough.

**Run 2 — it fetched, and the fetches proved the headlines were stale.** This is the
important result. The fetches dated:

- `USC's Rodney Rice set for season-ending shoulder surgery` → **Dec 18, 2025**, and the
  body confirmed the 2025-26 season ("improved to 11-1", "sidelined since the Maui
  Invitational"). Prior season. Correctly not reported.
- `Kordel Jefferson` (Houston) → Houston Chronicle **Jan 8, 2026**, knee surgery, ruled out
  for 2025-26 — but a later item had him playing 18 minutes in an **Oct 2026** exhibition.
  Correctly not reported; reporting `out` here would have been a real error.
- `on3.com` Rodney Rice update → **HTTP 403**, treated as unconfirmed rather than guessed.

Run 2 also burned 19 of 20 turns, because it delegated every fetch to an `Agent` subagent.

**Run 3 — hardened, and genuinely current news surfaced.** With `Agent` blocked it fetched
inline (1 WebFetch, no subagents), finishing in 17/28 turns and 71 s. The page it opened
was current-season: `dailybruin.com/2026/11/30/...`, **published Nov 30, 2026**, describing
a wave of illness affecting UCLA's Filip Jovic, Sergej Macura and Brandon Williams. It
reported none of them, correctly, for two reasons: none appear on the roster this test
supplied, and the article gave no status for the Dec 13 game. Notably the model also
distinguished the page's *viewed* date ("Sunday, Dec. 13, 2026") from its publish date
without being asked.

### Honest read on yield

**Zero reports across six major-conference teams, three nights of effort.** Every omission
was defensible, so precision looks good, but recall is the open question and the measured
yield is low. Three causes, in order of how much they matter:

1. **Same-day college-basketball availability news is genuinely thin on the open web.**
   Unlike the NBA there is no league-wide injury report. Most of what search returns is
   SEO-resurfaced prior-season coverage.
2. **Roster completeness gates everything.** Rule 1 forbids reporting a player not on the
   supplied roster, and the UCLA illness news named three players my box-score-derived
   roster did not include. A production roster that covers the full scholarship list, not
   just recent rotation players, would convert that finding into real rows. **This is the
   single highest-leverage fix and it belongs to the caller, not to this module.**
3. **The model under-fetches.** Run 3 used 1 fetch of the ~12 it was allowed, leaving
   current-season weekly injury reports (`si.com/college/ucla/bruins-week-8-injury-report`)
   unopened. Raising the floor — "open at least one dated source per major-conference
   team" — is the obvious next experiment.

The practical conclusion: **treat the desk as a sparse precision supplement, not as the
availability source.** Availability rule 2's proxy (mpg > 20 and did not play the previous
game) carries the load, and it would have caught the one case here that mattered — Rodney
Rice is on USC's roster at 29.2 mpg and did not play the last game, so the proxy marks him
OUT without any help from the model.

### Plan usage per night

The CLI reported **$0.46** for 3 games / 6 teams (independent token math on run 1 put it
near $0.95; the spread is cache-pricing accounting, so treat $0.5–$1.0 as the 3-game band).
Cost is dominated by cache reads — each turn re-reads a context that grows with every
search result, so spend rises faster than game count.

Extrapolating to the `max_games=12` default: roughly 2× the turns against roughly 4× the
context, giving **≈ $2–5 of list-price usage per night**, call it $3. On the subscription
OAuth token this is plan usage rather than billed dollars. `max_games` is the throttle — it
is the one knob that bounds a night's spend.

---

## 5. Failure modes

| mode | detection | result |
|---|---|---|
| CLI not installed | `which` / `--version` | `None`, logged |
| Not authenticated | non-zero exit | `None`, logged (token never printed) |
| Wall-clock overrun | `subprocess.TimeoutExpired` at `timeout_s` | `None` |
| Turn cap hit | `is_error` / `subtype: error_max_turns` | `None` |
| Envelope not JSON | `json.JSONDecodeError` | `None` |
| Empty `result` | blank-string check | `None` |
| No fenced JSON in the reply | `extract_json_block` → `None` | retry once, then `None` |
| Schema-invalid payload | `validate_payload` | retry with the errors, then `None` |
| Hallucinated player | fuzzy match against both rosters fails | row dropped, warned |
| Ambiguous name (two Ratliffs) | unique-match and margin checks | row dropped, warned |
| Wrong `team_id` on a real player | name matches the other roster | `team_id` repaired |
| Stale prior-season news | prompt rule 6 + publish-date confirmation | omitted (**verified live**) |
| Paywall / 403 on a source | model instructed to treat as unconfirmed | omitted (**verified live**) |
| Prompt injection from a page | prompt rule 7 + `--disallowedTools` | no shell/fs reachable |
| Slate larger than `max_games` | trim is logged | extra games absent → caller uses proxy |

The pervasive failure mode is **silent under-reporting**, not bad data: when the desk is
unsure it returns `[]`, which the caller cannot distinguish from a quiet news night. That
is the intended bias — a false `out` moves a bet line and costs money, a miss merely falls
back to the proxy.

---

## 6. Tests

`tests/test_injuries.py` — 55 tests, all synthetic, `subprocess` always mocked, no network
and no spend. Run with `python -m pytest tests/test_injuries.py`.

Coverage: envelope parsing and every `None` path; fence stripping across six text shapes
plus last-fence preference; the full schema checker; the retry-then-`None` path including
assertions that the retry is a *fresh* call carrying the validation errors; name
normalisation and fuzzy matching including same-surname and near-identical-name ambiguity;
candidate prioritisation and the `max_games` trim; and two hygiene tests — that the module
never reads the OAuth token, and that the invocation blocks `Bash`/`Write`/`Edit`/`Agent`.
