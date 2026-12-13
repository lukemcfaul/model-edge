# Model Edge — internal contracts

Shared contract between `pipeline/` (producer) and `site/` (consumer). Agents: do not change shapes without updating both sides and this file.

## site/data/days/YYYY-MM-DD.json  (one per day, ET dates)
```json
{
  "date": "2026-12-13",
  "generated_at": "2026-12-13T13:42:00Z",
  "injury_mode": "sonnet" | "proxy_only",
  "bets": [
    {
      "game_id": 401756123,
      "tip_et": "2026-12-13T19:00:00-05:00",
      "away": {"team_id": 150, "name": "Duke", "conf": "ACC", "rank": 2},
      "home": {"team_id": 153, "name": "North Carolina", "conf": "ACC", "rank": null},
      "line_home": -3.5,            // closing/current spread, home-relative (neg = home favored => market says home by 3.5)
      "book": "draftkings",
      "model_margin_home": -0.5,    // core-3 mean, availability-adjusted, home margin
      "edge": -4.0,                 // model_margin_home - (-line_home) = -0.5 - 3.5; negative => away side
      "side": "home" | "away",      // here: "away"
      "side_label": "Duke +3.5",
      "availability_term": 2.1,     // the gate value (same-direction requirement >= 0.1)
      "injuries": [
        {"team": "home", "player": "J. Smith", "mpg": 28.4, "status": "out",
         "source": "report" | "proxy", "note": "ankle — ruled out (ESPN, Dec 12)"}
      ]
    }
  ],
  "near_misses": [ /* same shape, plus "failed": ["edge<3" | "spread>12" | "gate"] */ ],
  "slate_size": 62, "candidates": 18
}
```

## site/data/ledger.json  (append-only, graded next morning)
```json
{
  "record": {"wins": 0, "losses": 0, "pushes": 0, "units": 0.0},
  "by_season": {"2027": {"wins": 0, "losses": 0, "pushes": 0, "units": 0.0}},
  "bets": [
    {"date": "2026-12-13", "game_id": 401756123, "side_label": "North Carolina +3.5",
     "line_home": -3.5, "edge": 4.7, "final_home": 78, "final_away": 74,
     "result": "win" | "loss" | "push" | "pending", "units": 0.909}
  ]
}
```
Grading: -110 flat 1u (win +0.909, loss −1, push 0). `site/data/index.json`: `{"days": ["2026-12-13", ...]}` newest first.

## pipeline/injuries.py output (Sonnet or fallback), consumed by availability.py
```json
{"game_id": 401756123, "reports": [
  {"team_id": 153, "player": "J. Smith", "status": "out|doubtful|questionable|probable|available|no_report",
   "note": "one line with source + date"}
]}
```

## Availability rules (verbatim, encoded in availability.py)
1. Report exists: out/doubtful → OUT; questionable → OUT iff did NOT play team's previous game; probable/available → AVAILABLE.
2. No report (or no_report): OUT iff season mpg > 20 AND did not play team's previous game. Else AVAILABLE.
"Played previous game" = minutes > 0 in team's most recent completed game (ESPN player box).

## The precommitted bet rule (from cbb-rapm docs/reports/strategy.md)
adjusted model margin = mean(bayes, effridge, elo) − 5.94·(net absent min-share diff, home−away) + 0.17·(player-impact diff via ratings_box snapshot);
bet iff |adjusted − line-implied| ≥ 3 AND |spread| ≤ 12 AND availability term ≥ 0.1 in the same direction (re-precommitted from 0.5 on 2026-12-12, pre-ledger). Flat 1u at −110.
