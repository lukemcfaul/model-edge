# Site report — `site/`

The Model Edge front end: a no-build static site that reads the pipeline's JSON
at runtime and renders four views. Built against `docs/CONTRACT.md`.
(§8 covers the Backtest view and `site/data/backtest.json`, which were added
after the original three-view build.)

---

## 1. What exists

```
site/
  index.html              app shell: topbar, 4 view containers, footer, meta/OG
  404.html                Pages deep-link catcher -> redirects into hash routing
  favicon.svg             violet tile + lime trend arrow
  assets/
    css/app.css           all styling; design tokens + light/dark in one place
    js/chart.js           the two SVG visuals (cumulative line, edge rail)
    js/app.js             routing, fetching, every view's DOM
    og.png                1200x630 social card
  dev-data/               FIXTURES ONLY — never written by the pipeline
    index.json  ledger.json  days/*.json   (15 days, 33 ledger bets)
  data/                   OWNED BY THE PIPELINE — the site only reads it
```

No framework, no bundler, no npm. Everything is served exactly as committed, so
the deploy step is a plain copy of `site/` (see §7).

---

## 2. Routing, data loading, and the dev toggle

**Hash routing**, deliberately — it needs no server rewrites and survives the
`/model-edge/` subpath for free.

| URL | View |
|---|---|
| `#/today` | the latest day in `index.json` |
| `#/today/2026-12-13` | that specific day's card |
| `#/record` | the ledger |
| `#/backtest` | the hindsight walk-forward log (§8) |
| `#/method` | the write-up |

Every asset and data URL is **relative** (`./assets/…`, `./data/…`), so the site
works from the subpath, from a domain root, or from `file://`-ish local servers
without configuration.

**Loading order.** On boot the app fetches `index.json` and `ledger.json` in
parallel, then the day file for the routed date. Each fetch goes through one
wrapper that converts a non-200, a network failure, or a JSON parse error into
`{ok:false}` — nothing throws, and every view has a designed state for "the data
isn't there". Day files are cached in memory, so date-stepping re-renders without
refetching.

**Dev toggle.** `?dev=1` switches the data root from `./data/` to `./dev-data/`.
A yellow banner says so, with a link back to live data. Hash links preserve the
query string, so the whole site stays in dev mode while you click around. Live:
`…/model-edge/`. Fixtures: `…/model-edge/?dev=1#/today`.

**404.html** handles typed deep links like `/model-edge/record`: it derives the
project base from the first path segment, promotes a known view segment into a
hash (`/model-edge/record` → `/model-edge/#/record`), keeps the query string, and
replaces the history entry. Verified to land on `/?x=1#/today` when served from a
domain root, which is the same logic one level up.

---

## 3. How the contract maps to the UI

### `days/YYYY-MM-DD.json` → **Today**

| Contract field | Where it lands |
|---|---|
| `date` | hero headline, formatted `Saturday, December 12` (parsed as a calendar date, never UTC-shifted) |
| `injury_mode` | hero badge: lime dot **Sonnet injury desk** / amber dot **Proxy only**, each with a hover title explaining what it means for trust |
| `slate_size`, `candidates`, `bets.length` | hero subline "62 games on the slate · 18 cleared the spread filter · 3 bets cleared all three", and the three stats in the empty state |
| `bets[]` | one card each |
| `tip_et` | `7:00 PM ET` — the wall clock is read straight out of the ISO string with a regex rather than converted through the viewer's timezone, so a reader in Berlin still sees the ET tip time |
| `book` | `DraftKings` etc. from a slug map; the pipeline's `consensus(9)` renders as "consensus of 9 books" |
| `away`/`home` `.name`, `.conf`, `.rank` | two-row matchup, rank as a chip, away first, `@` on the home row; the side we backed is bolded and tagged "◂ our side" |
| `side_label` | **the big unmissable number** on an accent band, with "1 unit / flat, −110" beside it. Hyphen-minus is upgraded to a real minus sign only when it precedes a digit, so `Texas A&M-Corpus Christi` survives |
| `line_home`, `model_margin_home`, `side` | converted to the backed side's perspective and shown as `market +3.5 · model −1.4` |
| `edge` | the **edge rail** (below) |
| `availability_term` | a meter against the 0.5 gate |
| `injuries[]` | chips grouped by team: player, mpg, status (color + word), source badge 📋 report / 🔁 proxy. Clicking a chip expands `note`; it is also the `title` for hover |
| `near_misses[]` + `failed[]` | collapsed "Almost" section; failure codes become plain English ("Edge under 3.0 points", "Spread outside ±12", "Availability term under 0.5") |

The card derives everything from the backed side so no number on screen needs the
reader to flip a sign in their head:

```
sideMarket   = side === "home" ?  line_home          : -line_home
sideMargin   = side === "home" ?  model_margin_home  : -model_margin_home
fairSpread   = -sideMargin
edge         = sideMargin + sideMarket        // always >= 0 for a real bet
```

This reproduces the contract's `edge` magnitude exactly on the real pipeline
output (checked against `site/data/days/2026-12-12.json`). If `line_home` or
`model_margin_home` were ever missing, the card falls back to `|edge|`.

### `ledger.json` → **Record**, and graded overlays on past cards

`bets[]` is indexed by `game_id`, so viewing a past day paints each card with its
result: a colored left rail, a result chip (`✓ Win +0.91u · 67–66`), and a
day-summary badge in the hero ("2-0 on the day, +1.82 units"). `pending` rows
render as "Ungraded" rather than disappearing.

On the Record view everything — KPIs, chart, season table, log — is computed from
`bets[]` so the numbers can never disagree with each other. `by_season` supplies
the season list (and is used verbatim for any season that has no rows in
`bets[]`), and `record` is treated as the pipeline's summary rather than a second
source of truth for the page.

### `index.json` → date navigation

`days` drives the prev/older/newer buttons, the `<select>` picker, and a "Latest"
shortcut. A date that is *not* in the index (a deep link, a gap in run history)
is still inserted into the picker so the control always agrees with the URL.

---

## 4. Design decisions

**It had to not look like Floor Time.** Floor Time is warm orange on near-white
with Geist/Barlow Condensed. Model Edge is **electric violet + acid lime** in
**Space Grotesk**, with hard-edged cards, uppercase letterspaced eyebrows, and a
saturated hero block. Nothing is shared between the two sites.

**Tokens.** One `:root` block holds the light palette; dark is redeclared under
`@media (prefers-color-scheme: dark)` scoped `:root:where(:not([data-theme="light"]))`
so a future explicit toggle can win in both directions. No color is defined only
inside a media query.

**The bet is the hero of its card.** Everything above `side_label` is context and
everything below is evidence; the bet itself is 2.1rem, bold, on an accent band.
The hero figure per view is exactly one: tonight's bet count on Today, total units
on Record.

**Three designed empty states**, because they will be the common case:
- *empty slate* (`bets: []`) — centred panel, "No bet tonight.", the three slate
  stats, a sentence explaining that passing is the system working, and a link to
  Method. Near-misses still render below it.
- *missing file* (404) — "Not published yet" for a future date, "No card for this
  date" for a past one, each with a route to the latest card.
- *no ledger yet* — Record explains that `ledger.json` appears after the first
  graded bet, and points at `?dev=1` for a preview.

**Method is deliberately unflattering.** The three conditions are cards; the
availability rules are restated in plain English under 📋/🔁 headings that match
the chips on the bet cards; and the backtest caveat is a bordered callout that
says 61.9% on 466 bets used perfect hindsight availability, is an upper bound
under ideal information rather than a forecast, and that the forward record is
the real test. "No money. Nothing is retracted. One line, one book." appears as
house rules, and the footer repeats the paper-trade framing on every view.

---

## 5. Dataviz compliance (skill invoked before any UI was written)

**Palette.** The reference palette was swapped for this brand's and re-validated
with `scripts/validate_palette.js` against *this site's* chart surfaces:

```
series-1 light  #5240e3  vs #fbfbff   → ALL CHECKS PASS
series-1 dark   #8d7bf7  vs #17161f   → ALL CHECKS PASS
(+ a reserved 2nd slot #eb6834 / #d95926 — validated as a pair, currently unused)
```

Status colors are the skill's fixed set (`good #0ca30c`, `warning #fab219`,
`serious #ec835a`, `critical #d03b3b`), kept out of the categorical run as the
validator's scope note requires, and checked separately for WCAG contrast against
the real surfaces. Where a status color is sub-3:1 on the light surface it never
carries meaning alone — every result and injury state ships **color + icon +
word** ("✓ Win", "✕ Loss", "out", "questionable"), and status *text* uses darker
text variants (`#0a7a0a`, `#b32d2d`, `#8a5e06`) rather than the mark color.

**Form choices.**
- *Cumulative units* — trend over time, one series → a line, no legend box (the
  title names it), 2px stroke, round joins, 10%-opacity area wash **split at the
  zero baseline** (accent above, critical below) via two clip paths. Gridlines are
  solid hairlines; the zero line is one step stronger. Labels are selective: the
  endpoint always, plus the extreme only when it is far enough from the endpoint
  to be a separate fact. Crosshair snaps to the nearest bet on hover **and** on
  keyboard (the frame is focusable; ←/→/Home/End/Esc), tooltip leads with the
  value and keys the series with a short line, and a **table-view twin** sits in
  the card footer behind "Show the table view". The container height includes the
  x-axis band, so the card never grows a nested scrollbar.
- *Edge rail* — "distance from a baseline" → a diverging bar growing off the
  market baseline with a 4px rounded data-end and an ≥8px model dot wearing a 2px
  surface ring. The 3.0-point gate is a threshold tick, so you see the bet clear
  the bar rather than being told it did; near-misses render the same bar in
  critical red, falling short of the tick. **It carries no numeric axis on
  purpose** — spread numbers run opposite to the direction of advantage, so a
  ticked axis would read backwards. The two numbers are printed in text directly
  above the rail, and the only quantity the geometry claims is the bar's length,
  which is directly labelled ("4.9 pts of edge"). Every mark has a `<title>`.
- *Availability term* — a single ratio against a limit → a **meter**, accent fill
  on an accent-soft track (same ramp) with the 0.5 gate as a tick; the fill turns
  critical when it is short.
- *Record headline* — four numbers → a **KPI row**, not a chart. Units is the hero
  figure (proportional figures, same sans); tables use `tabular-nums`.

**Anti-patterns checked:** no dual axis, no dashed gridlines, no value on every
point, no borders drawn around marks, no generated hues, no rainbow ramp, no
status color used as a series, no tooltip-only values, no skeleton flash (charts
hold the previous render at reduced opacity during a resize re-render), filters in
one row above the content they scope.

---

## 6. Verification

Served with `python3 -m http.server 8777` from `site/`, driven with Playwright
(Chromium, DPR 2). Console and page errors were collected on every run: **zero
errors**, apart from the deliberately-missing day file in the 404-state test.

Screenshots (written to the session scratchpad, not committed):

| Shot | What it proves |
|---|---|
| `today-light-desktop`, `today-dark-desktop` | 3 bet cards, both themes |
| `today-light-full` | full page: cards + "Almost" expanded with all four failure modes + an expanded injury note |
| `today-light-mobile`, `today-dark-mobile` (390px) | single-column cards, chips wrap, rails rescale |
| `tablet-today-light` (820px) | the 1-column/2-column grid break |
| `record-light-desktop`, `record-dark-desktop` | KPI row + chart with the crosshair and tooltip live |
| `record-light-full` | table view open: 30 cumulative rows, season table, full graded log |
| `record-dark-mobile` | KPI stack, chart at narrow width (end label moves above the dot), tables scroll inside their own container |
| `method-light-desktop`, `method-dark-mobile` | three condition cards, availability rules, the backtest callout |
| `empty-light-desktop`, `empty-dark-mobile` | the designed empty slate (Dec 11 fixture, `proxy_only`) |
| `past-day-light`, `past-day-dark-mobile` | graded overlays: result chips, colored rails, day-summary badge |
| `missing-day-dark` | the 404-for-a-date state, picker still agreeing with the URL |
| `live-data-light`, `live-record-light` | the real `site/data/` output rendering (currently an empty slate + an empty ledger) |

Interaction checks (scripted): chart keyboard stepping shows the same tooltip as
hover and Escape dismisses it; the table toggle renders 30 rows; tab switching
sets `aria-current` and the document title; date stepping rewrites the hash and
**keeps `?dev=1`**; resizing re-renders rails (492px → 328px) and the chart
without errors.

Layout: `document.body.scrollWidth === clientWidth` at **320px, 390px, 820px and
1280px** on all three views — no horizontal page scroll anywhere. Wide content
(the log, the season table, the cumulative table) scrolls inside its own
`overflow-x:auto` container.

Both themes were rendered via Playwright's `colorScheme`, i.e. through
`prefers-color-scheme`, not a class toggle.

---

## 7. What the workflow needs to know

- **Pages artifact dir = the repo's `site/` directory.** Upload it as-is. There is
  no build step, no `npm ci`, no output folder to resolve.
- **Do not strip `site/dev-data/`.** It is small (~90 KB) and it is what makes
  `?dev=1` work on the deployed site, which is the only way to exercise the bet-card
  UI on a night with no bets. If you ever do want it excluded, the site degrades
  gracefully — `?dev=1` would just show the "no card / no ledger" states.
- **`site/data/` is written only by the pipeline.** Nothing in `site/**` writes to
  it, and the site never assumes a file exists: a missing `index.json`,
  `ledger.json`, or day file each has a designed state. The site can be deployed
  before the pipeline has ever run.
- **Cache.** Data is fetched with `cache: "no-store"` so a fresh card shows up
  without a hard refresh. `index.html`, the CSS, and the JS are unversioned, so if
  Pages' CDN gets sticky on an asset after a redeploy, the fix is a query-string
  version on the two `<script>` tags and the stylesheet link.
- **External requests:** Google Fonts only (`fonts.googleapis.com`,
  `fonts.gstatic.com`), with a `system-ui` fallback stack. No other CDN.
- **Fixtures are regenerable.** The generator used for `site/dev-data/` lives in
  the session scratchpad, not the repo; the fixtures themselves are committed and
  internally consistent (every bet satisfies the three conditions, every near-miss
  fails exactly the filters it claims, every graded result agrees with its final
  score and the side taken, and every proxy "out" has mpg > 20).

---

## 8. The Backtest view

A fourth tab, `#/backtest`, publishing the history the betting rule was selected
on. It exists because the Method page was quoting "61.9% on 466 bets" as a bare
number with no way to check it; now the 466 bets are on the page.

### 8.1 `scripts/export_backtest.py` → `site/data/backtest.json`

Reads `../cbb-rapm` (read-only) and writes one file. **136 KB**, well inside the
300 KB budget. Run it with `python3 scripts/export_backtest.py`
(`--cbb-rapm PATH` / `--out PATH` if the checkout is elsewhere).

**The honest bet log is a join, not a file.** `strategy_bets.parquet` is 81,180
rows — every (family, half-life, config) the study searched, nearly all of it
in-sample. The walk-forward path where both the config *and* the half-life were
chosen on strictly earlier seasons lives in `strategy_selected.parquet`. So:

```
strategy_bets ⋈ strategy_selected[family == "agreement_gate"]
              on (family, season, halflife)      →  466 rows
```

which is `hoops.exp.edges.meta_ledger`. It reproduces `strategy.md` exactly:
**466 bets, 286-176-4, 61.90%, ROI +18.0% (+83.97u), 2019-11-12 → 2026-12-05,
eight evaluation seasons (2019–20 → 2026–27)**.

Two traps the script is written around, both documented in its docstring:

- `strategy_bets.cover` is the **game's** cover sign, `sign(actual_m − line_m)` —
  not the bet's result. The result is `side * cover` (+1/−1/0). Reading `cover`
  directly gives 51.7%; the right answer is 61.9%.
- `games.spread_close` is the posted home-relative number; the panel's `line_m`
  is the implied home margin. They are exact negations. `line_home` in the JSON
  is `spread_close`, matching `docs/CONTRACT.md`.

Team names come from `data/mbb/raw/teams_<season>.parquet`, using the
**`location`** column (`"North Carolina"`), which is what the pipeline puts in
`away.name`/`home.name` — not `display_name` (adds the mascot) or `short_name`
(abbreviates "State"). All 466 rows resolve; the script hard-fails if any do not.

The emitted shape, newest first:

```json
{ "generated_at": "...", "source": "...", "hindsight": "...",
  "summary": {"bets":466,"wins":286,"losses":176,"pushes":4,"win_pct":61.9,
              "units":83.974,"roi_pct":18.02,"span":"2019–20 → 2026–27",
              "seasons":8,"configs":[...],"rule_config":"adj:cons3:x3:sprd12:agr0.5",
              "by_season":{"2020":{...}, ...}},
  "gate_sensitivity": [{"gate":0.5,"arm":"pooled","bets":473,"wins":299,
                        "losses":168,"pushes":6,"win_pct":64.03,
                        "ci95":[59.5,68.4],"roi_pct":21.94}, ...],
  "bets": [{"date","season","away","home","neutral","line_home","side",
            "side_label","edge","availability_term","final_home","final_away",
            "result","units","config"}, ...] }
```

**The gate sweep** reuses `hoops.exp.strategy` rather than reimplementing it:
`load_panel()`, then the `adj:cons3:x3:sprd12:agr0.5` row out of
`enumerate_configs()` cloned seven times with only `agree_abs` varied
(0, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5), fed to `sides_for()`. Cover is
`sign(actual_m − line_m)`; intervals are `edges.clopper_pearson` (exact
binomial, over decisions). Two arms: **pooled** = all panel seasons 2015–2027,
**live** = 2024–27, the single-book era, matching `strategy.md`'s `ERAS`.

This reproduces the study's §5.2 ablation table cell-for-cell — gate 0 pooled
4,224 decisions at 53.55%, gate 0.5 pooled 467 decisions at 64.03%, live 166 at
62.05% — which is the script's own correctness check. (The JSON's `bets` counts
pushes; the report's column counts decisions, hence 473 vs 467.) The script also
asserts `strategy.PLAYER_W == 0.170` before trusting its own gate arithmetic.

### 8.2 The view

Structurally Record's twin — same KPI row, same table idioms, same result
chips — deliberately, so the comparison is apples to apples. Everything else is
built to stop a reader mistaking it for a live record:

- **A persistent banner** under the lede, `position: sticky` beneath the topbar
  on desktop (static under 640px, where the topbar grows a third row for the
  tabs): hindsight availability, upper bound under ideal information, and a link
  to the live Record. It is the only amber thing on the page.
- **A sepia token set, scoped to `#view-backtest`.** The violet accent and the
  white/slate card surfaces are re-pointed at warm browns and cream
  (`--accent`, `--accent-soft`, `--accent-deep`, `--surface-1/2`, `--lime`), in
  both themes, so the whole view reads as archival against the live site's
  electric violet. No new global tokens; nothing outside the view changes.
- **A `backtest` watermark chip on every single row** of the log (466 of them),
  plus one beside the season filter, each titled with the hindsight sentence.
- **A diagonal hatch** over the hero KPI tile, via an `::before` overlay driven
  by a `--hatch` token (lighter in dark, where it would otherwise shout).

Content: five KPIs with **win % as the hero figure** (it is the number people
quote, so it is the number that gets the hindsight label, `WIN % · HINDSIGHT`);
a one-line provenance note saying the selector landed on 3 variants of the rule
across the 8 seasons; a per-season table (always the full history); the complete
466-row log, scrolling inside `.log-wrap`; and the gate sweep with two paragraphs
of explanation.

The gate-sweep copy is written against what the table actually shows, not the
intuitive story: loosening the gate to 0 collapses the system to a plain
model-vs-market bet that does not clear break-even live; the *first notch* of a
gate is where nearly all of the result appears; and the rows above 1.0 look
spectacular (80%, 84.6%) on a few dozen bets — which is not evidence, and is
*more* inflated rather than less, because a louder gate means a louder piece of
hindsight. The 0.5 row is marked `◂ THE RULE` and says plainly that the gate was
fixed before publication and not chosen from this table.

The Method page's backtest callout gained a third paragraph linking to the new
view; `404.html`'s `views` map gained `backtest` so `/model-edge/backtest`
promotes to `#/backtest`.

### 8.3 Verification

Same harness as §6: `python3 -m http.server` from `site/`, Playwright Chromium
at DPR 2, console/pageerror/requestfailed collected on every page.

- **Zero console or page errors** across 32 page loads (4 views × 2 themes ×
  4 widths). The one error logged was a deliberate `/backtest` deep-link probe
  against `http.server`, which has no 404.html fallback the way Pages does.
- **No horizontal page scroll** (`body.scrollWidth === clientWidth`) at
  **320, 390, 820 and 1280px**, on all four views, in both themes. The 8-column
  log and 9-column gate table scroll inside their own `overflow-x:auto`
  containers (`min-width` 720px and 760px).
- **Both themes** driven through `prefers-color-scheme`, not a class toggle.
- Backtest renders 466 log rows, 467 `backtest` chips, 8 season rows, 7 gate
  rows, hero `61.9%` / `466 bets · 2019–20 → 2026–27`, `--accent` resolving to
  the sepia value in each theme, tab `aria-current` on Backtest and the document
  title `Model Edge — Backtest`.
- Interaction: the season picker re-scopes the KPIs and the log (2025–26 → 60
  rows, hero `55.0%`) without touching the season table.
- `#/method` → the new `#/backtest` link navigates and swaps the view.
- `404.html` promotes `/model-edge/backtest` → `/model-edge/#/backtest` (and
  `/backtest` → `/#/backtest` at a domain root) with no page errors.
- **The other three views are unchanged** — Today, Record and Method render
  identically off the same fixtures, verified in the same run.

The exporter also mirrors the file to `site/dev-data/backtest.json`, so `?dev=1`
exercises the view: the backtest is fixed history, so unlike the day cards there
is nothing to invent a fixture for. It writes nothing else — `data/days/` and
`data/ledger.json` remain the pipeline's.
