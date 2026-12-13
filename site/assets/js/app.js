/* ==========================================================================
   Model Edge — app.js
   Vanilla, no build step. Hash routing (#/today, #/today/YYYY-MM-DD, #/record,
   #/method). All data is fetched at runtime from RELATIVE paths so the site
   works from the /model-edge/ subpath. ?dev=1 reads ./dev-data/ instead of
   ./data/ so the UI is testable before the pipeline has ever run.
   ========================================================================== */
(function () {
  "use strict";

  /* ------------------------------------------------------------- config */
  var qs = new URLSearchParams(location.search);
  var DEV = qs.get("dev") === "1";
  var ROOT = DEV ? "./dev-data/" : "./data/";
  var GATE = 3, AVAIL_GATE = 0.1;

  var state = {
    index: null,      // {days:[...]}
    ledger: null,     // {record, by_season, bets}
    days: {},         // date -> {ok, data}
    date: null,
    season: "all",
    tableOpen: false,
    backtest: null,   // {summary, bets, gate_sensitivity} — fetched lazily
    btSeason: "all"
  };

  /* ------------------------------------------------------------ helpers */
  function h(tag, props, kids) {
    var n = document.createElement(tag);
    if (props) for (var k in props) {
      var v = props[k];
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k === "html") n.innerHTML = v;                       // author copy only
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    if (kids) (Array.isArray(kids) ? kids : [kids]).forEach(function (c) {
      if (c === null || c === undefined || c === false) return;
      n.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }

  function fetchJSON(path) {
    return fetch(path, { cache: "no-store" }).then(function (r) {
      if (!r.ok) return { ok: false, status: r.status };
      return r.json().then(function (d) { return { ok: true, data: d }; },
        function () { return { ok: false, status: "parse" }; });
    }, function () { return { ok: false, status: "network" }; });
  }

  var MONTHS = ["January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December"];
  var DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

  function parseDate(s) {                 // calendar-local, never UTC-shifted
    var p = String(s || "").split("-");
    return new Date(+p[0], +p[1] - 1, +p[2]);
  }
  function fmtLong(s) {
    var d = parseDate(s);
    if (isNaN(d)) return s;
    return DAYS[d.getDay()] + ", " + MONTHS[d.getMonth()] + " " + d.getDate();
  }
  function fmtShort(s) {
    var d = parseDate(s);
    if (isNaN(d)) return s;
    return MONTHS[d.getMonth()].slice(0, 3) + " " + d.getDate();
  }
  function fmtShortYear(s) {            // the backtest spans seven seasons
    var d = parseDate(s);
    if (isNaN(d)) return s;
    return MONTHS[d.getMonth()].slice(0, 3) + " " + d.getDate() + ", " + d.getFullYear();
  }
  function fmtMed(s) {
    var d = parseDate(s);
    if (isNaN(d)) return s;
    return DAYS[d.getDay()].slice(0, 3) + " " + MONTHS[d.getMonth()].slice(0, 3) + " " + d.getDate();
  }
  function todayET() {                     // ET calendar date in the viewer's browser
    try {
      return new Intl.DateTimeFormat("en-CA", {
        timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit"
      }).format(new Date());
    } catch (e) { return new Date().toISOString().slice(0, 10); }
  }
  function fmtTip(iso) {
    // the pipeline stamps tip_et with its own ET offset; read the wall clock
    // straight out of the string rather than through the viewer's timezone
    var m = /T(\d{2}):(\d{2})/.exec(String(iso || ""));
    if (!m) return "time TBD";
    var hh = +m[1], mm = m[2];
    var ap = hh >= 12 ? "PM" : "AM";
    var h12 = hh % 12 === 0 ? 12 : hh % 12;
    return h12 + ":" + mm + " " + ap + " ET";
  }
  function fmtStamp(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d)) return "";
    try {
      return new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", month: "short", day: "numeric",
        hour: "numeric", minute: "2-digit"
      }).format(d) + " ET";
    } catch (e) { return d.toISOString().slice(0, 16).replace("T", " ") + " UTC"; }
  }
  function num(n, d) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    return (+n).toFixed(d === undefined ? 1 : d);
  }
  function signed(n, d) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    var v = +n;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d === undefined ? 1 : d);
  }
  function spread(n) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    var v = +n;
    if (v === 0) return "PK";
    return (v > 0 ? "+" : "−") + (Math.abs(v) % 1 === 0 ? Math.abs(v) : Math.abs(v).toFixed(1));
  }
  var BOOKS = {
    draftkings: "DraftKings", fanduel: "FanDuel", betmgm: "BetMGM",
    caesars: "Caesars", pointsbet: "PointsBet", espnbet: "ESPN Bet",
    bet365: "bet365", consensus: "Consensus"
  };
  /* the pipeline writes side labels with a hyphen-minus ("Duke -3.5"); render a
     real minus sign, but only in front of a number so hyphenated school names
     (Texas A&M-Corpus Christi) survive intact */
  function prettyLabel(s) { return String(s || "").replace(/ -(\d)/g, " −$1"); }

  function bookName(b) {
    if (!b) return "book n/a";
    if (BOOKS[b]) return BOOKS[b];
    var c = /^consensus\((\d+)\)$/.exec(String(b));          // pipeline emits consensus(N)
    if (c) return "consensus of " + c[1] + " books";
    return String(b);
  }

  function seasonOf(dateStr) {             // NCAA season label: Nov 2026 -> "2027"
    var d = parseDate(dateStr);
    if (isNaN(d)) return "?";
    return String(d.getMonth() >= 6 ? d.getFullYear() + 1 : d.getFullYear());
  }

  /* bet perspective — everything the UI shows is from the side we backed */
  function perspective(bet) {
    var lh = bet.line_home, mm = bet.model_margin_home;
    var isHome = bet.side === "home";
    var mkt = (lh === null || lh === undefined) ? null : (isHome ? lh : -lh);   // our spread
    var modelMargin = (mm === null || mm === undefined) ? null : (isHome ? mm : -mm);
    var fair = modelMargin === null ? null : -modelMargin;                      // our fair line
    var edge = (mkt === null || modelMargin === null)
      ? Math.abs(bet.edge || 0)
      : Math.abs(modelMargin + mkt);
    return {
      market: mkt, fair: fair, edge: Math.round(edge * 10) / 10,
      spreadAbs: lh === null || lh === undefined ? null : Math.abs(lh),
      team: isHome ? (bet.home || {}).name : (bet.away || {}).name
    };
  }

  /* ------------------------------------------------------------- loading */
  function loadCore() {
    return Promise.all([
      fetchJSON(ROOT + "index.json"),
      fetchJSON(ROOT + "ledger.json")
    ]).then(function (r) {
      state.index = r[0].ok ? r[0].data : null;
      state.ledger = r[1].ok ? r[1].data : null;
    });
  }
  function loadDay(date) {
    if (state.days[date]) return Promise.resolve(state.days[date]);
    return fetchJSON(ROOT + "days/" + date + ".json").then(function (r) {
      state.days[date] = r;
      return r;
    });
  }
  function dayList() {
    var d = (state.index && Array.isArray(state.index.days)) ? state.index.days.slice() : [];
    d.sort(); d.reverse();
    return d;
  }

  /* ================================================================ TODAY */
  function renderToday() {
    var view = document.getElementById("view-today");
    var days = dayList();
    var date = state.date || days[0] || todayET();
    state.date = date;

    clear(view);
    view.appendChild(dateBar(date, days));
    var slot = h("div", { class: "today-slot" });
    view.appendChild(slot);
    slot.appendChild(h("p", { class: "loading", text: "Loading the card…" }));

    loadDay(date).then(function (res) {
      clear(slot);
      if (!res.ok) { slot.appendChild(noCard(date, res.status, days)); return; }
      var doc = res.data || {};
      var bets = Array.isArray(doc.bets) ? doc.bets : [];
      var graded = gradedMap();

      slot.appendChild(heroToday(doc, date, bets, graded));

      if (bets.length) {
        var grid = h("div", { class: "bet-grid" });
        bets.forEach(function (b) { grid.appendChild(betCard(b, graded[b.game_id])); });
        slot.appendChild(grid);
      } else {
        slot.appendChild(emptySlate(doc));
      }
      var nm = Array.isArray(doc.near_misses) ? doc.near_misses : [];
      if (nm.length) slot.appendChild(nearMisses(nm));

      var stamp = document.getElementById("footer-stamp");
      if (stamp) stamp.textContent = doc.generated_at ? "Card generated " + fmtStamp(doc.generated_at) : "";
      layoutRails();
    });
  }

  function gradedMap() {
    var m = {};
    var bets = (state.ledger && Array.isArray(state.ledger.bets)) ? state.ledger.bets : [];
    bets.forEach(function (b) { if (b && b.game_id !== undefined) m[b.game_id] = b; });
    return m;
  }

  function dateBar(date, allDays) {
    // a date that is not in index.json (a deep link, a gap in the run history)
    // still gets an entry, so the picker always agrees with the URL
    var days = allDays.slice();
    if (days.indexOf(date) === -1) { days.push(date); days.sort(); days.reverse(); }
    var i = days.indexOf(date);
    var newer = i > 0 ? days[i - 1] : null;
    var older = i < days.length - 1 ? days[i + 1] : null;

    var sel = h("select", {
      class: "ctrl", "aria-label": "Choose a date",
      onchange: function (e) { location.hash = "#/today/" + e.target.value; }
    });
    days.forEach(function (d) {
      sel.appendChild(h("option", { value: d, text: fmtMed(d), selected: d === date }));
    });

    return h("div", { class: "filterbar", role: "group", "aria-label": "Date" }, [
      h("span", { class: "fb-label", text: "Card for" }),
      h("button", {
        class: "ctrl ctrl-icon", type: "button", "aria-label": "Older card",
        disabled: !older, onclick: function () { if (older) location.hash = "#/today/" + older; }
      }, "‹"),
      sel,
      h("button", {
        class: "ctrl ctrl-icon", type: "button", "aria-label": "Newer card",
        disabled: !newer, onclick: function () { if (newer) location.hash = "#/today/" + newer; }
      }, "›"),
      allDays.length && allDays[0] !== date
        ? h("button", {
            class: "ctrl", type: "button", text: "Latest",
            onclick: function () { location.hash = "#/today/" + allDays[0]; }
          })
        : null
    ]);
  }

  function modeBadge(mode) {
    var sonnet = mode === "sonnet";
    return h("span", {
      class: "badge badge-on-accent",
      title: sonnet
        ? "An LLM injury desk read today's reports; availability came from the written word."
        : "No injury reports were read today. Availability was inferred from minutes played, which is the weaker path."
    }, [
      h("span", { class: "dot", style: "background:" + (sonnet ? "var(--lime)" : "#fab219") }),
      sonnet ? "Sonnet injury desk" : "Proxy only"
    ]);
  }

  function heroToday(doc, date, bets, graded) {
    var isPast = date < todayET();
    var resultLine = null;
    if (isPast && bets.length) {
      var w = 0, l = 0, p = 0, u = 0, pend = 0;
      bets.forEach(function (b) {
        var g = graded[b.game_id];
        if (!g || g.result === "pending") { pend++; return; }
        if (g.result === "win") w++; else if (g.result === "loss") l++; else p++;
        u += +g.units || 0;
      });
      if (w + l + p > 0) {
        resultLine = w + "-" + l + (p ? "-" + p : "") + " on the day, " +
          signed(u, 2) + " units" + (pend ? " (" + pend + " ungraded)" : "");
      }
    }
    var n = bets.length;
    return h("section", { class: "hero" }, [
      h("div", {}, [
        h("p", { class: "eyebrow", text: isPast ? "Card for" : "Tonight's card", id: "today-h" }),
        h("h1", { text: fmtLong(date) }),
        h("p", {
          class: "hero-sub",
          text: (doc.slate_size || 0) + " games on the slate · " + (doc.candidates || 0) +
                " cleared the spread filter · " + n + (n === 1 ? " bet" : " bets") + " cleared all three"
        }),
        h("div", { class: "hero-badges" }, [
          modeBadge(doc.injury_mode),
          resultLine ? h("span", { class: "badge badge-on-accent", text: resultLine }) : null,
          !isPast && n ? h("span", { class: "badge badge-lime", text: "Posted before tip" }) : null
        ])
      ]),
      h("div", { class: "hero-figure" }, [
        h("span", { class: "hf-value", text: String(n) }),
        h("span", { class: "hf-label", text: n === 1 ? "bet on the board" : "bets on the board" })
      ])
    ]);
  }

  /* ------------------------------------------------------------ bet card */
  function betCard(bet, grade) {
    var pv = perspective(bet);
    var away = bet.away || {}, home = bet.home || {};
    var isHome = bet.side === "home";
    var res = grade && grade.result ? grade.result : null;

    var card = h("article", {
      class: "card bet" + (res && res !== "pending" ? " is-" + res : ""),
      "aria-label": "Bet: " + (bet.side_label || "")
    });

    /* top meta */
    var top = h("div", { class: "bet-top" }, [
      h("span", { class: "tip-time", text: fmtTip(bet.tip_et) }),
      h("span", { class: "sep", text: "·" }),
      h("span", { text: bookName(bet.book) })
    ]);
    if (res) top.appendChild(h("span", { class: "sep", text: "·" }));
    if (res) top.appendChild(resultChip(res, grade));
    card.appendChild(top);

    var body = h("div", { class: "bet-body" });

    /* matchup, pick-first typography */
    var mu = h("div", { class: "matchup" }, [
      teamRow(away, !isHome, null),
      teamRow(home, isHome, "at")
    ]);
    body.appendChild(mu);

    /* the bet */
    body.appendChild(h("div", { class: "thebet" }, [
      h("div", {}, [
        h("span", { class: "tb-label", text: "The bet" }),
        h("span", { class: "tb-value", text: prettyLabel(bet.side_label) || "—" })
      ]),
      h("div", { class: "tb-stake" }, [
        h("div", { text: "1 unit" }),
        h("div", { text: "flat, −110" })
      ])
    ]));

    /* the edge, visualised */
    var railSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    railSvg.setAttribute("class", "rail");
    railSvg.dataset.edge = String(pv.edge);
    body.appendChild(h("div", { class: "rail-block" }, [
      h("div", { class: "rail-head" }, [
        h("p", { class: "eyebrow", text: "Model vs market" }),
        h("p", { class: "rail-reads" }, [
          "market ", h("b", { text: spread(pv.market) }),
          " · model ", h("b", { text: spread(pv.fair) })
        ])
      ]),
      railSvg
    ]));

    /* the availability gate */
    body.appendChild(gateMeter(bet.availability_term));

    /* the injuries behind the bet */
    var inj = Array.isArray(bet.injuries) ? bet.injuries : [];
    if (inj.length) {
      var block = h("div", { class: "inj-block" }, [
        h("p", { class: "eyebrow", text: "Why the model moved (" + inj.length + ")" })
      ]);
      [["away", away.name], ["home", home.name]].forEach(function (pair) {
        var list = inj.filter(function (x) { return (x.team || "") === pair[0]; });
        if (!list.length) return;
        var chips = h("div", { class: "chips" });
        var g = h("div", { class: "inj-group" }, [
          h("p", { class: "inj-team", text: pair[1] || pair[0] }), chips
        ]);
        list.forEach(function (x) { addChip(chips, g, x); });
        block.appendChild(g);
      });
      var untagged = inj.filter(function (x) { return x.team !== "home" && x.team !== "away"; });
      if (untagged.length) {
        var chips2 = h("div", { class: "chips" });
        var g2 = h("div", { class: "inj-group" }, [h("p", { class: "inj-team", text: "Reported" }), chips2]);
        untagged.forEach(function (x) { addChip(chips2, g2, x); });
        block.appendChild(g2);
      }
      body.appendChild(block);
    }

    card.appendChild(body);
    return card;
  }

  function teamRow(team, isPick, at) {
    var kids = [];
    if (at) kids.push(h("span", { class: "at", text: at === "at" ? "@" : at }));
    if (team.rank) kids.push(h("span", { class: "rank", text: "#" + team.rank }));
    kids.push(h("span", { class: "team", text: team.name || "TBD" }));
    if (team.conf) kids.push(h("span", { class: "conf", text: team.conf }));
    if (isPick) kids.push(h("span", { class: "pickmark", text: "◂ our side" }));
    return h("div", { class: "matchup-row" + (isPick ? " is-pick" : "") }, kids);
  }

  var STATUS_WORD = {
    out: "out", doubtful: "doubtful", questionable: "questionable",
    probable: "probable", available: "available", no_report: "no report"
  };
  function addChip(chips, group, x) {
    var st = String(x.status || "no_report").toLowerCase();
    var note = h("p", { class: "inj-note", hidden: true, text: x.note || "No note supplied." });
    var btn = h("button", {
      type: "button", class: "chip st-" + st, "aria-expanded": "false",
      title: x.note || "", onclick: function () {
        var open = note.hidden;
        note.hidden = !open;
        btn.setAttribute("aria-expanded", open ? "true" : "false");
      }
    }, [
      h("span", { class: "st-dot" }),
      h("span", { class: "who", text: x.player || "Unnamed" }),
      h("span", { class: "mpg", text: (x.mpg || x.mpg === 0 ? num(x.mpg, 1) + " mpg" : "mpg n/a") }),
      h("span", { class: "st", text: STATUS_WORD[st] || st }),
      h("span", {
        class: "src", "aria-hidden": "true",
        title: x.source === "report" ? "From an injury report" : "Inferred from minutes played"
      }, x.source === "report" ? "📋" : "🔁"),
      h("span", { class: "sr-only", text: x.source === "report" ? " from report" : " proxied" })
    ]);
    chips.appendChild(btn);
    group.appendChild(note);
  }

  function gateMeter(term) {
    var t = (term === null || term === undefined || isNaN(term)) ? null : +term;
    var pct = t === null ? 0 : Math.max(2, Math.min(100, (t / 3) * 100));
    var short = t !== null && t < AVAIL_GATE;
    return h("div", { class: "meter" }, [
      h("div", { class: "meter-head" }, [
        h("span", { text: "Availability term" }),
        h("span", {}, [
          h("b", { text: t === null ? "—" : num(t, 1) }),
          h("span", { text: short ? " · below the 0.1 gate" : " · clears the 0.1 gate" })
        ])
      ]),
      h("div", {
        class: "meter-track", role: "img",
        "aria-label": "Availability term " + (t === null ? "unknown" : num(t, 1)) +
                      " against a gate of 0.1" + (short ? " — below the gate" : " — clears the gate")
      }, [
        h("div", { class: "meter-fill" + (short ? " is-short" : ""), style: "width:" + pct + "%" }),
        h("div", { class: "meter-tick", style: "left:" + ((AVAIL_GATE / 3) * 100) + "%", title: "0.1 gate" })
      ]),
      h("div", { class: "meter-foot" }, [
        h("span", { text: "0" }),
        h("span", { text: "gate 0.1" }),
        h("span", { text: "3.0+" })
      ])
    ]);
  }

  function resultChip(result, grade) {
    var map = {
      win: ["rc-win", "✓", "Win"], loss: ["rc-loss", "✕", "Loss"],
      push: ["rc-push", "=", "Push"], pending: ["rc-pending", "•", "Ungraded"]
    };
    var m = map[result] || map.pending;
    var kids = [h("span", { class: "rc-icon", "aria-hidden": "true", text: m[1] }), m[2]];
    if (grade && result !== "pending") {
      kids.push(" " + signed(grade.units, 2) + "u");
      if (grade.final_home !== null && grade.final_home !== undefined) {
        kids.push(h("span", {
          class: "rc-score",
          text: " · " + grade.final_away + "–" + grade.final_home
        }));
      }
    }
    return h("span", { class: "result-chip " + m[0] }, kids);
  }

  /* --------------------------------------------------------- empty state */
  function emptySlate(doc) {
    return h("section", { class: "empty" }, [
      h("div", { class: "empty-mark" }, [svgIcon("shield")]),
      h("div", {}, [
        h("h2", { text: doc.date && doc.date < todayET() ? "No bet that night." : "No bet tonight." }),
        h("p", { text: "The model looked at the whole slate and nothing cleared all three conditions. " +
          "That is the system working: it is built to pass, and most nights it does." })
      ]),
      h("div", { class: "empty-stats" }, [
        stat(String(doc.slate_size || 0), "games scanned"),
        stat(String(doc.candidates || 0), "inside the 12-point cap"),
        stat("0", "cleared the gate")
      ]),
      h("p", {
        text: (doc.injury_mode === "proxy_only"
          ? "Injury reports were unavailable today, so availability came from the minutes proxy alone. "
          : "") + "Near-misses are listed below if you want to see how close it came."
      }),
      h("p", {}, [h("a", { href: "#/method", text: "What the three conditions are →" })])
    ]);
  }
  function stat(v, l) {
    return h("div", { class: "empty-stat" }, [
      h("div", { class: "es-v num", text: v }), h("div", { class: "es-l", text: l })
    ]);
  }
  function noCard(date, status, days) {
    var future = date > todayET();
    return h("section", { class: "empty" }, [
      h("div", { class: "empty-mark" }, [svgIcon("clock")]),
      h("div", {}, [
        h("h2", { text: future ? "Not published yet." : "No card for this date." }),
        h("p", {
          text: future
            ? "Cards go up the morning of the slate, once lines are posted and the injury desk has run."
            : "The pipeline has no file for " + fmtLong(date) + ". Either it had not started yet, or the run did not finish."
        })
      ]),
      days.length
        ? h("p", {}, [h("a", { href: "#/today/" + days[0], text: "Go to the latest card (" + fmtMed(days[0]) + ") →" })])
        : h("p", { text: "No days are listed in index.json yet — the first nightly run will create them." }),
      DEV ? null : h("p", { class: "chart-note", text: "Previewing the UI with sample data? Append ?dev=1 to the URL." })
    ]);
  }
  function svgIcon(kind) {
    var NS = "http://www.w3.org/2000/svg";
    var s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("width", "26"); s.setAttribute("height", "26");
    s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor");
    s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round");
    s.setAttribute("stroke-linejoin", "round"); s.setAttribute("aria-hidden", "true");
    var p = document.createElementNS(NS, "path");
    p.setAttribute("d", kind === "clock"
      ? "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z"
      : "M12 3 4 6v6c0 4.4 3.4 8.4 8 9 4.6-.6 8-4.6 8-9V6l-8-3Z");
    s.appendChild(p);
    return s;
  }

  /* ---------------------------------------------------------- near-miss */
  var FAIL_WORDS = {
    "edge<3": "Edge under 3.0 points",
    "spread>12": "Spread outside ±12",
    "gate": "Availability term under 0.1"
  };
  function nearMisses(list) {
    var d = h("details", { class: "almost" });
    d.appendChild(h("summary", {}, [
      "Almost — " + list.length + " game" + (list.length === 1 ? "" : "s") + " that failed one filter",
      h("span", { class: "count", text: "tap to expand" })
    ]));
    var wrap = h("div", { class: "nm-list" });
    list.forEach(function (b) {
      var pv = perspective(b);
      var away = (b.away || {}).name || "TBD", home = (b.home || {}).name || "TBD";
      var fails = Array.isArray(b.failed) ? b.failed : [];
      wrap.appendChild(h("div", { class: "nm" }, [
        h("div", { class: "nm-game" }, [
          away + " @ ", h("b", { text: home }),
          h("div", { class: "nm-nums num",
            text: "would have been " + (prettyLabel(b.side_label) || "—") + " · market " + spread(pv.market) +
                  " · model " + spread(pv.fair) + " · edge " + num(pv.edge, 1) +
                  " · availability " + num(b.availability_term, 1) })
        ]),
        h("div", { class: "nm-fails" }, fails.length
          ? fails.map(function (f) { return h("span", { class: "fail-chip", text: FAIL_WORDS[f] || f }); })
          : [h("span", { class: "fail-chip", text: "filtered" })])
      ]));
    });
    d.appendChild(wrap);
    return d;
  }

  /* --------------------------------------------------------- rail layout */
  function layoutRails() {
    document.querySelectorAll("svg.rail").forEach(function (svg) {
      var w = svg.parentElement ? svg.parentElement.clientWidth : 0;
      if (!w) return;
      window.MEChart.renderEdgeRail(svg, {
        edge: +svg.dataset.edge || 0, gate: GATE, width: w,
        short: (+svg.dataset.edge || 0) < GATE
      });
    });
  }

  /* =============================================================== RECORD */
  function renderRecord() {
    var view = document.getElementById("view-record");
    clear(view);
    var led = state.ledger;
    if (!led || !Array.isArray(led.bets)) {
      view.appendChild(h("h1", { id: "record-h", text: "Record" }));
      view.appendChild(h("div", { class: "msg" }, [
        h("p", {}, [h("strong", { text: "No ledger yet." })]),
        h("p", { text: "ledger.json has not been published. It appears the morning after the first graded bet." }),
        DEV ? null : h("p", { text: "To preview the Record view with sample data, append ?dev=1 to the URL." })
      ]));
      return;
    }

    var all = led.bets.slice().sort(function (a, b) {
      return a.date === b.date ? 0 : (a.date < b.date ? -1 : 1);
    });
    var seasons = {};
    all.forEach(function (b) { seasons[seasonOf(b.date)] = 1; });
    Object.keys(led.by_season || {}).forEach(function (s) { seasons[s] = 1; });
    var seasonKeys = Object.keys(seasons).sort().reverse();
    if (state.season !== "all" && seasonKeys.indexOf(state.season) === -1) state.season = "all";

    var scoped = state.season === "all" ? all : all.filter(function (b) { return seasonOf(b.date) === state.season; });
    var graded = scoped.filter(function (b) { return b.result === "win" || b.result === "loss" || b.result === "push"; });
    var t = tally(graded);

    view.appendChild(h("h1", { id: "record-h", text: "Record" }));
    view.appendChild(h("p", { class: "lede", text:
      "Every bet this site has published, graded at the close. Flat one unit at −110: a win pays 0.909, a loss costs 1.00, a push is nothing." }));

    /* one filter row, scoping everything below it */
    if (seasonKeys.length > 1) {
      var sel = h("select", {
        class: "ctrl", "aria-label": "Season",
        onchange: function (e) { state.season = e.target.value; renderRecord(); }
      });
      sel.appendChild(h("option", { value: "all", text: "All seasons", selected: state.season === "all" }));
      seasonKeys.forEach(function (s) {
        sel.appendChild(h("option", { value: s, text: seasonLabel(s), selected: state.season === s }));
      });
      view.appendChild(h("div", { class: "filterbar" }, [h("span", { class: "fb-label", text: "Season" }), sel]));
    }

    /* KPI row — one hero figure, the rest are stat tiles */
    var roi = t.n ? (t.units / t.n) * 100 : 0;
    view.appendChild(h("div", { class: "kpis" }, [
      h("div", { class: "card kpi kpi-hero" }, [
        h("div", { class: "k-label", text: "Units" }),
        h("div", { class: "k-value", text: signed(t.units, 2) }),
        h("div", { class: "k-sub", text: t.n + " graded bet" + (t.n === 1 ? "" : "s") +
          (t.pending ? " · " + t.pending + " ungraded" : "") })
      ]),
      kpi("Record", t.wins + "-" + t.losses + (t.pushes ? "-" + t.pushes : ""),
        t.n ? (100 * t.wins / Math.max(1, t.wins + t.losses)).toFixed(1) + "% against the spread" : "no decisions yet"),
      kpi("ROI", (roi > 0 ? "+" : roi < 0 ? "−" : "") + Math.abs(roi).toFixed(1) + "%",
        "per unit risked", roi > 0 ? "v-pos" : roi < 0 ? "v-neg" : null),
      kpi("Break-even", "52.4%", "the number to beat at −110")
    ]));

    /* the cumulative-units chart */
    view.appendChild(chartCard(graded));

    /* per-season table */
    view.appendChild(h("div", { class: "section-head" }, [h("h2", { text: "By season" })]));
    view.appendChild(seasonTable(all, seasonKeys, led.by_season || {}));

    /* full graded log, newest first */
    view.appendChild(h("div", { class: "section-head" }, [
      h("h2", { text: "Every bet" }),
      h("span", { class: "note", text: "newest first" })
    ]));
    view.appendChild(logTable(scoped.slice().reverse()));
  }

  function seasonLabel(s) { return (+s - 1) + "–" + String(s).slice(2); }
  function kpi(label, value, sub, cls) {
    return h("div", { class: "card kpi" }, [
      h("div", { class: "k-label", text: label }),
      h("div", { class: "k-value num" + (cls ? " " + cls : ""), text: value }),
      h("div", { class: "k-sub", text: sub })
    ]);
  }
  function tally(list) {
    var t = { wins: 0, losses: 0, pushes: 0, units: 0, n: 0, pending: 0 };
    list.forEach(function (b) {
      if (b.result === "win") t.wins++;
      else if (b.result === "loss") t.losses++;
      else if (b.result === "push") t.pushes++;
      else { t.pending++; return; }
      t.units += +b.units || 0; t.n++;
    });
    t.units = Math.round(t.units * 1000) / 1000;
    return t;
  }

  function chartCard(graded) {
    var pts = [], cum = 0;
    graded.forEach(function (b) {
      cum = Math.round((cum + (+b.units || 0)) * 1000) / 1000;
      pts.push({ date: b.date, label: prettyLabel(b.side_label) || "bet", result: b.result, units: +b.units || 0, cum: cum });
    });

    var frame = h("div", { class: "chart-frame" }, [
      h("div", { class: "chart-svg-host" }),
      h("div", { class: "tip", hidden: true })
    ]);
    var table = h("div", { class: "table-wrap", hidden: !state.tableOpen });
    var toggle = h("button", {
      class: "linkbtn", type: "button",
      text: state.tableOpen ? "Hide the table view" : "Show the table view",
      onclick: function () {
        state.tableOpen = !state.tableOpen;
        table.hidden = !state.tableOpen;
        toggle.textContent = state.tableOpen ? "Hide the table view" : "Show the table view";
      }
    });

    if (pts.length) {
      var tb = h("table", { class: "tbl" }, [
        h("caption", { text: "Cumulative units after each graded bet" }),
        h("thead", {}, [h("tr", {}, [
          h("th", { class: "l", text: "Date" }), h("th", { class: "l", text: "Bet" }),
          h("th", { text: "Result" }), h("th", { text: "Units" }), h("th", { text: "Cumulative" })
        ])])
      ]);
      var tbody = h("tbody");
      pts.forEach(function (p) {
        tbody.appendChild(h("tr", {}, [
          h("td", { class: "l", text: fmtShort(p.date) }),
          h("td", { class: "l team-cell", text: p.label }),
          h("td", { text: p.result }),
          h("td", { text: signed(p.units, 3) }),
          h("td", { text: signed(p.cum, 2) })
        ]));
      });
      tb.appendChild(tbody);
      table.appendChild(tb);
    }

    var card = h("section", { class: "card card-pad chart-card" }, [
      h("div", { class: "chart-head" }, [
        h("div", {}, [
          h("h2", { text: "Cumulative units" }),
          h("p", { class: "sub", text: "Running profit and loss in units, one step per graded bet. Above the zero line is profit." })
        ])
      ]),
      frame,
      h("div", { class: "chart-foot" }, [
        h("p", { class: "chart-note", text: pts.length
          ? "Bets in order of settlement; the axis is ticked by date. Hover, or focus the chart and use ← →."
          : "No graded bets yet." }),
        pts.length ? toggle : null
      ]),
      table
    ]);

    if (pts.length) {
      requestAnimationFrame(function () {
        window.MEChart.renderCumulative(frame, pts, {
          ariaLabel: "Cumulative units after each graded bet, ending at " +
            signed(pts[pts.length - 1].cum, 2) + " units",
          formatTick: fmtShort, formatDate: fmtMed
        });
      });
    }
    return card;
  }

  function seasonTable(all, seasonKeys, bySeason) {
    var tb = h("table", { class: "tbl" }, [
      h("thead", {}, [h("tr", {}, [
        h("th", { class: "l", text: "Season" }), h("th", { text: "W" }), h("th", { text: "L" }),
        h("th", { text: "P" }), h("th", { text: "Win %" }), h("th", { text: "Units" }), h("th", { text: "ROI" })
      ])])
    ]);
    var body = h("tbody");
    seasonKeys.forEach(function (s) {
      var list = all.filter(function (b) { return seasonOf(b.date) === s; });
      var t = list.length ? tally(list) : seasonFallback(bySeason[s]);
      var dec = t.wins + t.losses;
      body.appendChild(h("tr", {}, [
        h("td", { class: "l team-cell", text: seasonLabel(s) }),
        h("td", { text: t.wins }), h("td", { text: t.losses }), h("td", { text: t.pushes }),
        h("td", { text: dec ? (100 * t.wins / dec).toFixed(1) + "%" : "—" }),
        h("td", { class: t.units > 0 ? "v-pos" : t.units < 0 ? "v-neg" : "", text: signed(t.units, 2) }),
        h("td", { text: t.n ? signed((t.units / t.n) * 100, 1) + "%" : "—" })
      ]));
    });
    tb.appendChild(body);
    return h("div", { class: "card card-pad" }, [h("div", { class: "table-wrap" }, [tb])]);
  }
  function seasonFallback(r) {
    r = r || {};
    var t = { wins: +r.wins || 0, losses: +r.losses || 0, pushes: +r.pushes || 0, units: +r.units || 0, pending: 0 };
    t.n = t.wins + t.losses + t.pushes;
    return t;
  }

  function logTable(rows) {
    var tb = h("table", { class: "tbl" }, [
      h("thead", {}, [h("tr", {}, [
        h("th", { class: "l", text: "Date" }), h("th", { class: "l", text: "Bet" }),
        h("th", { text: "Edge" }), h("th", { class: "l", text: "Final" }),
        h("th", { class: "l", text: "Result" }), h("th", { text: "Units" })
      ])])
    ]);
    var body = h("tbody");
    rows.forEach(function (b) {
      var scored = b.final_home !== null && b.final_home !== undefined;
      body.appendChild(h("tr", {}, [
        h("td", { class: "l" }, [h("a", { href: "#/today/" + b.date, text: fmtShort(b.date) })]),
        h("td", { class: "l team-cell", text: prettyLabel(b.side_label) || "—" }),
        h("td", { text: num(Math.abs(b.edge), 1) }),
        h("td", { class: "l", text: scored ? b.final_away + "–" + b.final_home : "—" }),
        h("td", { class: "l" }, [resultChip(b.result || "pending", null)]),
        h("td", {
          class: (b.result === "win" ? "v-pos" : b.result === "loss" ? "v-neg" : ""),
          text: b.result === "pending" ? "—" : signed(b.units, 3)
        })
      ]));
    });
    tb.appendChild(body);
    return h("div", { class: "card card-pad" }, [h("div", { class: "table-wrap log-wrap" }, [tb])]);
  }

  /* ============================================================= BACKTEST */
  /* The hindsight walk-forward log. Structurally this is Record's twin, but it
     is framed as history that knew the future: a sepia token set (see
     #view-backtest in the CSS), a persistent banner, and a "backtest" chip on
     every single row. Nothing here is a forward result. */

  var HINDSIGHT_SHORT =
    "Hindsight availability: the backtest knew who actually played. Not a forward record.";

  function btBanner() {
    return h("aside", { class: "bt-banner", role: "note" }, [
      h("p", { class: "bt-tag", text: "⚠ Hindsight — not a live result" }),
      h("p", {}, [
        "Every bet below was reconstructed ", h("strong", { text: "after the games were played" }),
        ", using ", h("strong", { text: "perfect knowledge of who was available" }),
        ". Live, that is the one thing nobody has at bet time. Read these numbers as an ",
        h("strong", { text: "upper bound under ideal information" }), ", never as a forecast — the real test is the ",
        h("a", { href: "#/record", text: "live Record" }), "."
      ])
    ]);
  }

  function loadBacktest() {
    if (state.backtest) return Promise.resolve(state.backtest);
    return fetchJSON(ROOT + "backtest.json").then(function (r) {
      state.backtest = r;
      return r;
    });
  }

  function renderBacktest() {
    var view = document.getElementById("view-backtest");
    clear(view);
    view.appendChild(h("h1", { id: "backtest-h", text: "Backtest" }));
    view.appendChild(h("p", { class: "lede", text:
      "The walk-forward history the betting rule was selected on — every bet it would have made, " +
      "season by season, with the hindsight it had and the live record does not." }));
    view.appendChild(btBanner());
    var slot = h("div", { class: "bt-slot" });
    view.appendChild(slot);
    slot.appendChild(h("p", { class: "loading", text: "Loading the backtest…" }));

    loadBacktest().then(function (res) {
      clear(slot);
      if (!res.ok || !res.data || !Array.isArray(res.data.bets)) {
        slot.appendChild(h("div", { class: "msg" }, [
          h("p", {}, [h("strong", { text: "No backtest file." })]),
          h("p", { text: "data/backtest.json has not been exported yet. It is written by " +
            "scripts/export_backtest.py from the strategy study's walk-forward bet log." })
        ]));
        return;
      }
      paintBacktest(slot, res.data);
    });
  }

  function paintBacktest(slot, doc) {
    var sum = doc.summary || {};
    var all = doc.bets.slice();                 // exporter writes newest first

    var bySeason = sum.by_season || {};
    var seasonKeys = {};
    all.forEach(function (b) { if (b.season) seasonKeys[String(b.season)] = 1; });
    Object.keys(bySeason).forEach(function (s) { seasonKeys[s] = 1; });
    seasonKeys = Object.keys(seasonKeys).sort().reverse();
    if (state.btSeason !== "all" && seasonKeys.indexOf(state.btSeason) === -1) state.btSeason = "all";

    var scoped = state.btSeason === "all"
      ? all
      : all.filter(function (b) { return String(b.season) === state.btSeason; });
    var t = tally(scoped);
    var dec = t.wins + t.losses;
    var winPct = dec ? (100 * t.wins / dec) : null;
    var roi = t.n ? (t.units / t.n) * 100 : 0;

    /* one filter row, scoping the figures and the log beneath it */
    if (seasonKeys.length > 1) {
      var sel = h("select", {
        class: "ctrl", "aria-label": "Season",
        onchange: function (e) { state.btSeason = e.target.value; renderBacktest(); }
      });
      sel.appendChild(h("option", { value: "all", text: "All seasons", selected: state.btSeason === "all" }));
      seasonKeys.forEach(function (s) {
        sel.appendChild(h("option", { value: s, text: seasonLabel(s), selected: state.btSeason === s }));
      });
      slot.appendChild(h("div", { class: "filterbar" }, [
        h("span", { class: "fb-label", text: "Season" }), sel,
        h("span", { class: "bt-chip", text: "backtest" })
      ]));
    }

    /* headline figures — win% is the hero here, because it is the number the
       rule was selected on and the number people will quote */
    slot.appendChild(h("div", { class: "kpis" }, [
      h("div", { class: "card kpi kpi-hero bt-hero" }, [
        h("div", { class: "k-label", text: "Win % · hindsight" }),
        h("div", { class: "k-value", text: winPct === null ? "—" : winPct.toFixed(1) + "%" }),
        h("div", { class: "k-sub", text: t.n + " bet" + (t.n === 1 ? "" : "s") +
          (state.btSeason === "all" && sum.span ? " · " + sum.span : "") })
      ]),
      kpi("Record", t.wins + "-" + t.losses + (t.pushes ? "-" + t.pushes : ""), "against the spread"),
      kpi("ROI", signed(roi, 1) + "%", "per unit risked", roi > 0 ? "v-pos" : roi < 0 ? "v-neg" : null),
      kpi("Units", signed(t.units, 2), "flat 1u at −110", t.units > 0 ? "v-pos" : t.units < 0 ? "v-neg" : null),
      kpi("Break-even", "52.4%", "the number to beat at −110")
    ]));

    /* provenance, in one line, so the figures above are not free-floating */
    var ruleSeasons = {}, allSeasons = {};
    all.forEach(function (b) {
      allSeasons[b.season] = 1;
      if (b.config === sum.rule_config) ruleSeasons[b.season] = 1;
    });
    var nAll = Object.keys(allSeasons).length, nRule = Object.keys(ruleSeasons).length;
    slot.appendChild(h("p", { class: "chart-note", text:
      "Walk-forward: for each season the config and the half-life were both chosen on strictly earlier seasons, so " +
      "the selection is not peeking either. Across the " + nAll + " seasons the selector landed on " +
      ((sum.configs || []).length || "a few") + " variants of the same rule — the headline one, " +
      (sum.rule_config || "") + ", in " + nRule + " of them. The season table below is the whole history; the " +
      "figures above follow the season picker." }));

    /* per-season table (always the full history, not the season filter) */
    slot.appendChild(h("div", { class: "section-head" }, [
      h("h2", { text: "By season" }),
      h("span", { class: "note", text: "whole history, hindsight availability" })
    ]));
    slot.appendChild(btSeasonTable(all, seasonKeys));

    /* the full log */
    slot.appendChild(h("div", { class: "section-head" }, [
      h("h2", { text: "Every backtest bet" }),
      h("span", { class: "note", text: scoped.length + " rows · newest first" })
    ]));
    slot.appendChild(btLogTable(scoped));

    /* gate sensitivity */
    slot.appendChild(gateSensitivity(doc.gate_sensitivity));
  }

  function btSeasonTable(all, seasonKeys) {
    var tb = h("table", { class: "tbl" }, [
      h("caption", { text: "Backtest record by season — hindsight availability throughout." }),
      h("thead", {}, [h("tr", {}, [
        h("th", { class: "l", text: "Season" }), h("th", { text: "Bets" }),
        h("th", { text: "W" }), h("th", { text: "L" }), h("th", { text: "P" }),
        h("th", { text: "Win %" }), h("th", { text: "Units" }), h("th", { text: "ROI" })
      ])])
    ]);
    var body = h("tbody");
    seasonKeys.forEach(function (s) {
      var t = tally(all.filter(function (b) { return String(b.season) === s; }));
      var dec = t.wins + t.losses;
      body.appendChild(h("tr", {}, [
        h("td", { class: "l team-cell", text: seasonLabel(s) }),
        h("td", { text: t.n }),
        h("td", { text: t.wins }), h("td", { text: t.losses }), h("td", { text: t.pushes }),
        h("td", { text: dec ? (100 * t.wins / dec).toFixed(1) + "%" : "—" }),
        h("td", { class: t.units > 0 ? "v-pos" : t.units < 0 ? "v-neg" : "", text: signed(t.units, 2) }),
        h("td", { text: t.n ? signed((t.units / t.n) * 100, 1) + "%" : "—" })
      ]));
    });
    tb.appendChild(body);
    return h("div", { class: "card card-pad" }, [h("div", { class: "table-wrap" }, [tb])]);
  }

  function btLogTable(rows) {
    var tb = h("table", { class: "tbl bt-log-tbl" }, [
      h("thead", {}, [h("tr", {}, [
        h("th", { class: "l", text: "Date" }), h("th", { class: "l", text: "Game" }),
        h("th", { class: "l", text: "Bet" }), h("th", { text: "Edge" }),
        h("th", { text: "Gate" }), h("th", { class: "l", text: "Result" }),
        h("th", { text: "Units" }), h("th", { class: "l", text: "Basis" })
      ])])
    ]);
    var body = h("tbody");
    rows.forEach(function (b) {
      body.appendChild(h("tr", {}, [
        h("td", { class: "l", text: fmtShortYear(b.date) }),
        h("td", { class: "l team-cell", text: (b.away || "?") + " @ " + (b.home || "?") }),
        h("td", { class: "l team-cell", text: prettyLabel(b.side_label) || "—" }),
        h("td", { text: num(Math.abs(b.edge), 1) }),
        h("td", { text: b.availability_term === null || b.availability_term === undefined
          ? "—" : num(b.availability_term, 2) }),
        h("td", { class: "l" }, [resultChip(b.result || "pending", null)]),
        h("td", {
          class: (b.result === "win" ? "v-pos" : b.result === "loss" ? "v-neg" : ""),
          text: b.result === "pending" ? "—" : signed(b.units, 3)
        }),
        h("td", { class: "l" }, [h("span", { class: "bt-chip", title: HINDSIGHT_SHORT, text: "backtest" })])
      ]));
    });
    tb.appendChild(body);
    return h("div", { class: "card card-pad" }, [h("div", { class: "table-wrap log-wrap" }, [tb])]);
  }

  /* --------------------------------------------------- gate sensitivity */
  function gateSensitivity(rows) {
    var wrap = h("div", {});
    wrap.appendChild(h("div", { class: "section-head" }, [
      h("h2", { text: "What the availability gate is worth" }),
      h("span", { class: "note", text: "one knob, held everything else fixed" })
    ]));

    var prose = h("div", { class: "card card-pad" }, [
      h("p", { class: "sub", html:
        'The rule demands an availability term of at least <strong>0.1</strong>, pointing the same way as the bet. ' +
        'That one threshold is the whole thesis — it is what makes this an injury system rather than a ratings ' +
        'system. Below it is swept from <strong>0</strong> (take every 3-point edge, injuries or not) up to ' +
        '<strong>1.5</strong> (only loud absences), with the edge and spread filters left exactly where the rule ' +
        'puts them. <strong>Pooled</strong> is all twelve seasons in the study panel; <strong>live</strong> is the ' +
        '2024–27 single-book era, where the line data looks like what the site actually gets now.' }),
      h("p", { class: "sub", html:
        'At gate 0 the system is a plain model-versus-market bet and it does not clear break-even live. The first ' +
        'notch of a gate is where almost all of the result appears. Past the gate the measured rate keeps climbing — but ' +
        'so does the width of the interval, and the rows above 1.0 are a few dozen bets, which is no evidence at ' +
        'all. Worse, the gate is read off <strong>hindsight availability</strong>: a louder gate means a louder ' +
        'piece of information the site will not have at bet time, so the top rows are where this table is most ' +
        'inflated, not least. The intervals are exact binomial (Clopper–Pearson) on decisions; most of these rows ' +
        'overlap each other.' })
    ]);

    if (!Array.isArray(rows) || !rows.length) {
      prose.appendChild(h("p", { class: "chart-note", text: "The sweep is not in this export." }));
      wrap.appendChild(prose);
      return wrap;
    }

    var gates = [];
    rows.forEach(function (r) { if (gates.indexOf(r.gate) === -1) gates.push(r.gate); });
    gates.sort(function (a, b) { return a - b; });
    function cell(g, arm) {
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].gate === g && rows[i].arm === arm) return rows[i];
      }
      return null;
    }

    var tb = h("table", { class: "tbl gate-tbl" }, [
      h("caption", { text: "Gate sweep — bets (pushes included), cover rate over decisions with an exact 95% " +
        "binomial interval, and ROI at −110. Hindsight availability throughout; the precommitted gate is 0.1 (reset from 0.5 on Dec 12, 2026, before any live bet was graded)." }),
      h("thead", {}, [
        h("tr", { class: "grp" }, [
          h("th", { class: "l", text: "" }),
          h("th", { class: "g", colspan: "4", text: "Pooled" }),
          h("th", { class: "g", colspan: "4", text: "Live (walk-forward)" })
        ]),
        h("tr", {}, [
          h("th", { class: "l", text: "Gate" }),
          h("th", { text: "Bets" }), h("th", { text: "Win %" }), h("th", { text: "95% CI" }), h("th", { text: "ROI" }),
          h("th", { text: "Bets" }), h("th", { text: "Win %" }), h("th", { text: "95% CI" }), h("th", { text: "ROI" })
        ])
      ])
    ]);
    var body = h("tbody");
    gates.forEach(function (g) {
      var isRule = Math.abs(g - AVAIL_GATE) < 1e-9;
      var tr = h("tr", { class: isRule ? "is-rule" : null }, [
        h("td", { class: "l" }, [
          (+g).toFixed(2).replace(/0$/, ""),
          isRule ? h("span", { class: "gate-mark", text: " ◂ the rule" }) : null
        ])
      ]);
      ["pooled", "live"].forEach(function (arm) {
        var r = cell(g, arm);
        if (!r) {
          tr.appendChild(h("td", { text: "—" })); tr.appendChild(h("td", { text: "—" }));
          tr.appendChild(h("td", { text: "—" })); tr.appendChild(h("td", { text: "—" }));
          return;
        }
        tr.appendChild(h("td", { text: r.bets }));
        tr.appendChild(h("td", { text: r.win_pct === null || r.win_pct === undefined ? "—" : num(r.win_pct, 1) + "%" }));
        tr.appendChild(h("td", { class: "ci", text: (r.ci95 && r.ci95.length === 2)
          ? num(r.ci95[0], 1) + "–" + num(r.ci95[1], 1) : "—" }));
        tr.appendChild(h("td", {
          class: r.roi_pct > 0 ? "v-pos" : r.roi_pct < 0 ? "v-neg" : "",
          text: r.roi_pct === null || r.roi_pct === undefined ? "—" : signed(r.roi_pct, 1) + "%"
        }));
      });
      body.appendChild(tr);
    });
    tb.appendChild(body);
    prose.appendChild(h("div", { class: "table-wrap" }, [tb]));
    prose.appendChild(h("p", { class: "chart-note", text:
      "Read this as a sensitivity check. The rule launched at a 0.5 gate from the backtest study, then was deliberately " +
      "re-precommitted to 0.1 on Dec 12, 2026 — after seeing this table, but before any live bet was graded — trading " +
      "win rate for volume. The live record from here on is the test of that choice." }));
    wrap.appendChild(prose);
    return wrap;
  }

  /* =============================================================== METHOD */
  var METHOD_HTML = [
    '<h1 id="method-h">Method</h1>',
    '<p class="lede">One model, three conditions, a rule written down before any of these bets existed. ',
    'Everything on this page is a paper trade — no money is wagered, and nothing here is advice.</p>',

    '<h2>The rule</h2>',
    '<p>Three ratings — a Bayesian ridge, an efficiency ridge, and an Elo — are averaged into one expected ',
    'margin for the home team. That number is then adjusted for who is actually going to play: it drops by ',
    '<strong>5.94 points per unit of net absent minute-share</strong> (home minus away) and moves ',
    '<strong>0.17 points per unit of player-impact difference</strong> from the box-score ratings snapshot. ',
    'The result is the model line. Compare it to the book\'s line, and a bet exists only when all three of ',
    'these hold at once:</p>',

    '<div class="conditions">',
    '  <div class="card cond"><div class="c-n">1</div><h3>At least 3 points of edge</h3>',
    '  <p>The model line and the market line must disagree by 3.0 points or more. Under that, the ',
    '  disagreement is inside the noise of the ratings themselves.</p></div>',
    '  <div class="card cond"><div class="c-n">2</div><h3>Spread inside ±12</h3>',
    '  <p>Only games the market considers competitive. Blowout lines are where the model\'s margin ',
    '  assumptions break down and where garbage time decides the cover.</p></div>',
    '  <div class="card cond"><div class="c-n">3</div><h3>Availability term ≥ 0.1, same direction</h3>',
    '  <p>The edge has to come from the availability adjustment, not from the ratings alone — and it has to ',
    '  point the same way as the bet. This is an injury-driven system or it is nothing.</p></div>',
    '</div>',

    '<p>Stake is flat: <strong>one unit at −110</strong>, every time, no confidence weighting. A win returns ',
    '+0.909 units, a loss −1.000, a push 0. Cards are published before tip and are never edited afterwards; ',
    'grading happens the next morning from final scores.</p>',

    '<h2>How availability is decided</h2>',
    '<p>Every player on both rosters lands in one of two paths. The rules are fixed in code, not judged ',
    'game by game:</p>',
    '<h3>If there is an injury report <span class="badge badge-accent">📋 report</span></h3>',
    '<ul>',
    '  <li><strong>Out or doubtful</strong> → counted as out.</li>',
    '  <li><strong>Questionable</strong> → counted as out <em>only if</em> they also did not play in their ',
    '  team\'s previous game. A questionable player who suited up last time is treated as available.</li>',
    '  <li><strong>Probable or available</strong> → counted as available.</li>',
    '</ul>',
    '<h3>If there is no report <span class="badge badge-accent">🔁 proxy</span></h3>',
    '<ul>',
    '  <li>Counted as out <em>only if</em> they average more than 20 minutes a game <em>and</em> did not play ',
    '  in their team\'s previous game. Everyone else is treated as available.</li>',
    '</ul>',
    '<p>"Did not play in the previous game" means zero minutes in the team\'s most recent completed game, ',
    'read from the box score. On nights when the injury desk cannot run, every player goes down the proxy ',
    'path and the card is badged <strong>proxy only</strong> — the weaker of the two states, and worth ',
    'discounting accordingly.</p>',

    '<h2>What the backtest did and did not prove</h2>',
    '<div class="callout">',
    '  <p class="co-tag">⚠ Read this before you read the record</p>',
    '  <p>The rule was fit and tested on history, where it hit <strong>61.9% on 466 bets</strong>. That ',
    '  number used <strong>perfect hindsight availability</strong>: the backtest knew exactly who played, ',
    '  because the games had already happened. Live, nobody knows that at bet time — the site has to guess ',
    '  from reports and minutes, and it will be wrong sometimes.</p>',
    '  <p>So treat 61.9% as an <strong>upper bound under ideal information</strong>, not a forecast. The ',
    '  honest test is the forward record on the <a href="#/record">Record</a> page: every bet published ',
    '  before tip, graded, nothing removed. A real sample takes hundreds of bets — at a handful of bets a ',
    '  week, that is seasons, not weeks. Expect long stretches that look like nothing.</p>',
    '  <p>Every one of those 466 bets is listed on the <a href="#/backtest">Backtest</a> page, season by ',
    '  season, along with a sweep of the availability gate so you can see how much of the result hangs on ',
    '  that one threshold. It is kept on its own page, in its own colours, so it is never read as a record.</p>',
    '</div>',

    '<h2>House rules</h2>',
    '<ul>',
    '  <li><strong>Nothing is retracted.</strong> Published cards stay published, including the bad ones.</li>',
    '  <li><strong>One line, one book.</strong> The card records the number and the book it was taken from. ',
    '  No shopping for a better close after the fact.</li>',
    '  <li><strong>No money.</strong> This is a public paper trade kept for accountability, not a tout ',
    '  service, and not betting advice.</li>',
    '  <li><strong>Near-misses are shown.</strong> Games that failed one filter are listed under each card, ',
    '  so the filters can be judged rather than taken on faith.</li>',
    '</ul>',
    '<p class="chart-note">Ratings and the underlying team model come from ',
    '<a href="https://lukemcfaul.github.io/cbb-rapm/">Floor Time</a>, the analytics site this model is built on.</p>'
  ].join("\n");

  function renderMethod() {
    var view = document.getElementById("view-method");
    if (view.dataset.ready) return;
    view.innerHTML = '<div class="prose">' + METHOD_HTML + "</div>";
    view.dataset.ready = "1";
  }

  /* ================================================================ ROUTE */
  var VIEWS = ["today", "record", "backtest", "method"];
  function currentRoute() {
    var hash = location.hash.replace(/^#\/?/, "");
    var parts = hash.split("/").filter(Boolean);
    var v = VIEWS.indexOf(parts[0]) >= 0 ? parts[0] : "today";
    return { view: v, arg: parts[1] || null };
  }
  function route() {
    var r = currentRoute();
    VIEWS.forEach(function (v) {
      var el = document.getElementById("view-" + v);
      if (el) el.hidden = v !== r.view;
      var tab = document.querySelector('.tab[data-view="' + v + '"]');
      if (tab) { if (v === r.view) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current"); }
    });
    document.title = r.view === "today" ? "Model Edge" : "Model Edge — " + r.view[0].toUpperCase() + r.view.slice(1);

    if (r.view === "today") {
      if (r.arg && /^\d{4}-\d{2}-\d{2}$/.test(r.arg)) state.date = r.arg;
      renderToday();
    } else if (r.view === "record") {
      renderRecord();
    } else if (r.view === "backtest") {
      renderBacktest();
    } else {
      renderMethod();
    }
  }

  /* resize: re-render the rails and the chart, holding the old frame */
  var rt;
  window.addEventListener("resize", function () {
    clearTimeout(rt);
    document.querySelectorAll(".chart-frame").forEach(function (f) { f.classList.add("is-stale"); });
    rt = setTimeout(function () {
      layoutRails();
      if (currentRoute().view === "record") renderRecord();
      document.querySelectorAll(".chart-frame").forEach(function (f) { f.classList.remove("is-stale"); });
    }, 180);
  });

  /* ------------------------------------------------------------- startup */
  function boot() {
    if (DEV) {
      var b = document.getElementById("dev-banner");
      if (b) b.hidden = false;
    }
    window.addEventListener("hashchange", route);
    loadCore().then(route, route);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
