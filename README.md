# SportsAnalyzer

A personal, locally run football analytics and betting system. It pulls in data from several free sports-data APIs and from scraped injury news, reconciles all of it into one consistent model of teams, players and matches, runs statistical and machine-learning models to estimate match probabilities, compares those to bookmaker odds to find value, and places and tracks bets on Stake. Staking strategies such as fractional Kelly and automatic compounding are configurable. A clean, minimal dashboard shows the whole thing.

> **For a new chat / new developer:** start with **Project handover** below. It is kept up to date after every piece of work and says what the owner wants, how everything works, what is done, what is not, and the rules that must not be broken. The numbered sections after it are the original design brief. **How the whole system works, from data to settled bet:** [docs/how-it-works.md](docs/how-it-works.md).

---

## Easy guide: turning SportsAnalyzer on and off

**One shortcut does everything (since 2026-12-05):** double-click **SportsAnalyzer** on your desktop
(or `Start SportsAnalyzer.cmd` in this folder). On a fresh start it:
1. **updates to the newest version** from GitHub (only fast-forwards, and only when this folder is on `main` with
   no files changed by hand; without a network it starts the version that is here);
2. **reinstalls Python / dashboard packages** whose lists changed since the last start (the first start after this
   change does both once, 1–2 minutes);
3. starts **Docker Desktop** if it isn't running (Docker runs the database);
4. starts the **database** and applies any database updates;
5. starts the **API server** in a minimised window called *SportsAnalyzer API* (automation, collector, scraper,
   predictions, strategies, training);
6. starts the **dashboard** in a minimised window called *SportsAnalyzer dashboard* and opens
   **http://localhost:5173**;
7. waits up to 75 s for the **Stake helper** to check in; if no Stake tab does, it opens Stake in Chrome (log in
   there if asked).
8. opens the **log window** *SportsAnalyzer logs*: a normal console window that shows every event from every
   part of the app live, errors in red with their tracebacks (switch: `startup.open_log_window`). The first time it
   builds the log tool (about a minute). Closing it changes nothing; the **Logs** page shows the same events.

**Clicked while the app is running**, the same shortcut asks: **Enter** = open the dashboard (also after 15 s
without a key), **R** = restart with the newest version, **S** = stop everything (since 2026-12-11 also the
database and Docker Desktop, like the dashboard's **Stop everything** button). If a training run is going it
says so first (stopping ends it; the app starts it again by itself later). `Stop SportsAnalyzer.cmd` in this folder
stops only the API and dashboard (the database keeps running in Docker). Switches and waits:
`[startup]` in `config/settings.toml` (`update_on_start`, `open_stake`, `menu_seconds`, `helper_wait_seconds`).

**What each piece is**
| Piece | What it does | If it's off |
|---|---|---|
| Docker Desktop + database | Stores every match, player, prediction and bet | Everything shows "Database offline". Since 2026-12-09 the API starts Docker Desktop and the database again by itself after two failed checks a minute apart (`[database_watchdog]`, `backend/core/db_watchdog.py`) |
| **API server** (port 8000) | The engine behind the dashboard. It answers the dashboard's questions and runs the background jobs: settling bets and running strategies every 15 min, re-predicting matches every 6 h, the free-API collector, the always-on scraper, and training runs | The dashboard shows "API offline" and nothing updates |
| Dashboard (port 5173) | The website you look at | The page doesn't load |
| Chrome + Stake Helper extension + logged-in stake.com tab | Reads your Stake balance/bets and places approved bets | "Stake helper offline"; no bets can be placed (everything else works) |
| Log window *SportsAnalyzer logs* (optional) | Shows the app's log live: what each part did and every error | Nothing changes; open it again from the Logs page or with `.\salog.ps1 follow` |

**Where to see what went wrong:** the **Logs** page (health strip at the top: stalled automation, failed steps,
dead training runs, stuck Stake orders), or in PowerShell in this folder:
`.\salog.ps1 summary` (health), `.\salog.ps1 errors --since 1d` (errors with tracebacks), `.\salog.ps1 follow`
(live), `.\salog.ps1 -c stake,helper --since 2h`, `.\salog.ps1 -g timeout`, `.\salog.ps1 --help`.

**One-time setup on a new computer** (already done on this laptop): install Docker Desktop, Python 3.12 and Node.js;
then in this folder: `copy .env.example .env` (fill in keys), `python -m venv .venv`,
`.venv\Scripts\python -m pip install -e ".[dev]" xgboost`,
`.venv\Scripts\python -m pip install torch==2.15.0+cu132 --index-url https://download.pytorch.org/whl/cu132`,
`npm --prefix frontend install`, and once: `powershell -ExecutionPolicy Bypass -File scripts\create-desktop-shortcut.ps1`
(puts the one **SportsAnalyzer** shortcut on the desktop and removes the older Start/Stop shortcuts it made).

**Updating to the newest version:** click the shortcut and press **R** (or, when the app is off, just click it).

---

## Project handover (last updated 2026-12-25)

Read this first in a new chat. Newest changes come first under the status table, each with its reason, evidence and tests.

### Current state in short (2026-12-25)

**What it is.** A local app that predicts football matches in ten leagues (top two of England, Spain, Italy, Germany,
France), looks for bets on Stake, places them through a Chrome helper and learns from the results. It needs nobody while
the computer, the app and a logged-in Stake tab are on.

**The loop, every 15 minutes** (`backend/automation.py`):
1. **Collect:** final scores, fixtures, news, match stats and prices. Sources: ESPN, API-Football (Pro until 4 January
   2027, not renewed; the free sources carry on), Bzzoiro, football-data.org, football-data.co.uk, The Odds API (prices only).
2. **Settle:** every leg and slip gets its result; real ones are checked against Stake's own.
3. **Correct:** the pick correction is refitted if anything settled, then used by the bets that follow.
4. **Bet:** each strategy that is on builds at most one slip (three steps, see "Bets on most match days again"). Paper
   slips are only recorded; the Compounder's go to Stake by themselves (`auto`).
5. **Send:** the helper in the Stake tab asks for approved orders and places them. **Tab closed = the order waits.**

**The models.** The betting model is the ML ensemble, today one member: a regression on chances created. XGBoost, a neural
net, Dixon-Coles and Elo are trained as well and join when they help. No model ever sees odds.

| Log loss, 32,314 past matches (lower is better) | 1X2 | Over/under 2.5 | Both teams score |
|---|---|---|---|
| Betting model | 1.0160 | 0.6761 | 0.6846 |
| The model until 24 December | 1.0187 | 0.6776 | 0.6853 |

**How it learns from results** (checked on the live data on 2026-12-25):

| What | When | Evidence |
|---|---|---|
| Form, ratings, tables | about an hour after new scores | 44,278 finished matches, newest 21 December, in the current predictions |
| Pick correction | within 15 minutes of a result | a 60% "over 2.5" is bet as 55.0% with the results until 1 December, 56.8% until 12 December, 58.3% with all 3,267; the stored map is exactly the refitted one |
| The models | every 7 days or 200 new results | runs 20 to 23 finished; next by 31 December |

Learning doesn't mean steady improvement: a few hundred results next to 44,000 change little. The last real gain came
from a better method. On the owner's own 200 settled picks the correction makes the chances too low (most were picked as
the likeliest, before the value rule); on the 3,067 forward-test picks it helps.

**Is it making money? No, not yet.** Settled on 25 December: picks won 62.3% where their odds needed 61.2%, about break-even
(305 different picks, so luck still moves it by 10 points). Slips need every leg: 10 of 31 real ones won (−₹3.46), 45 of 198
paper ones (−₹53.98). The bookmakers' closing odds are still better than the model (0.021 on 1X2 over 403 live matches), and
in past seasons the Compounder's rules lost about 5.6% of each stake. The new model has no settled bets yet: judge it after
a few hundred. **Don't raise stakes before the Performance report shows picks worth more than their price at the close.**

**Checked on 2026-12-25:** all pages' API routes answer; no stuck slips or legs; no failing jobs; the only errors of the day
had repaired themselves; real slip #257 was placed on Stake by the app alone.

**Known and harmless:** Bastia - Red Star (5 December 2025) was awarded, not played. Three matches of 15 December 2026
(Barnsley - MK Dons, Doncaster - Oxford, Peterborough - Notts County) came in under the Championship and have no result from
any source. None of the four can be bet or learned from.

**When something looks wrong**
| You see | Do this |
|---|---|
| "Stake helper offline", or a real slip stays "approved" | Open stake.com in Chrome and log in. Orders go out by themselves; a changed price or a kick-off cancels them safely. After 10 minutes Windows shows a notification, if notifications are on in Windows |
| No bets | Bet slips page: the funnel names the step that removed the matches |
| Pages don't load | Click the desktop shortcut |
| Anything else | Logs page, errors first |

### What the owner wants (condensed)
- A **local** football analysis + betting system for **themselves**: the top-5 European leagues **and their second tiers** (ENG1/2, ESP1/2, ITA1/2, GER1/2, FRA1/2). Markets: **1X2, Over/Under 2.5, BTTS**.
- Data from **free API plans only** (slow multi-day collection is fine), and **scraping done by an in-app open-source tool (Scrapy)** whose activity is visible on the dashboard. Not ad-hoc scraping by the assistant.
- **Import much more from the free API providers**, through a background collector the owner **switches on and off on
  the website**, per provider, always inside each free plan's limits (2026-11-26).
- **Advanced models, with different models per league considered** (2026-11-26): every model family has a global
  version and per-league versions, and the better one is used per league.
- **Player-level analysis:** how teams play with and without each player; how players do against the kind of opponent they face next; **3D team style maps**.
- **"Crazy" ML** that **must never base predictions on bookmaker odds** (odds are only the price/payout). See §5.0. This is the owner's most important rule.
- Bets placed on **Stake** (INR wallet, ₹500 deposited) through automation, tested with **₹1 bets**. **End goal: fully automatic betting** with **compounding**. On the Overview page the owner sets **which strategies run, the % of winnings reinvested**, and each strategy's mode **paper / approve / auto**.
- **Real, trained machine-learning models** (not just statistical baselines), trained on **all** collected data **including the scraped player data**, with **visible training progress** on the dashboard. Separate models per league are fine, but **teams from different leagues meet** (European cups, domestic cups, promotion/relegation), so strength must be comparable **across leagues**. Use the laptop's **GPU (NVIDIA RTX 4050 Laptop, 6 GB, CUDA driver 610)** for training.
- **Individual player information** in the app: player pages with minutes, stats, impact with/without, form.
- **Player and squad models:** how much each player adds; **which lineup from the current squad plays best** (squad
  coordination); and **transfer what-ifs**: "if this player joins, how much do the team's win chances rise?".
- **One model family across leagues:** per-league models are fine, but **teams from different leagues meet**, so the
  models must share one cross-league strength scale (European and domestic cups, promotion and relegation).

**Betting requirements (added 2026-11-25):**
- The system **doesn't bet on every prediction.** It selects bets, and may include **low- and mid-probability
  outcomes** when Stake's price makes them good value, not only favourites. Each strategy has a confidence band
  (min/max model probability). This needs **Stake's live odds** (captured by the helper).
- **Multi bets (accumulators):** combine several selections into one Stake multi, where all legs must win for the
  combined payout.
- **Estimated total payout** of all bets currently in play (and the stake at risk), shown on the dashboard.
- **Only very sure bets once the Stake wallet is above ₹5,000 (added 2026-12-04):** see "Only very sure" below.
- **Large bets need approval even in Auto mode:** above an approval threshold (e.g. ₹1,000, set by the owner) a bet
  waits for the owner's click before it goes to Stake.
- **Cash-out:** show Stake's current cash-out value for open bets, and let the owner cash out from the dashboard.
- A polished, clean, minimal dark dashboard. The owner wants to **see the commands that run** (Terminal tabs) and **check the UI regularly**.
- The owner is new to Claude Code; explain plainly. **Keep this README current** so a fresh chat can continue.

### Hard rules
0. **No hard-coded values (owner's rule, 2026-11-26).** Every tunable number, date, threshold, budget, interval,
   season list, league/provider ID, URL and word list lives in **`config/settings.toml`** (commented), read through
   `backend/core/settings.py` (`cfg("section.key")`) and, in the dashboard, `frontend/src/lib/settings.ts`
   (`setting('section.key')`). Values that can be worked out from the data are derived (e.g. the default backtest start
   season, season choices on the Training page, the comparison model). The **Settings** page edits any value; edits go to
   `config/settings.local.json` (git-ignored) and override the defaults. `tests/test_settings.py` fails if a setting used
   in code is missing, or if a numeric constant or fixed date appears in backend code. Stays out of settings on purpose:
   secrets and money caps (`.env`), names (columns, features, statuses, the three markets) and maths constants.
1. **Models never use odds as inputs** or blend toward the market (§5.0). Enforced by `tests/test_odds_firewall.py`. Prices live in `odds_quotes` / `stake_outcomes` and are read only by `backend/evaluation`, `backend/strategies` and `backend/execution`.
2. **Secrets never go to GitHub** (the repo is public). Keys live in `.env` (git-ignored); only `.env.example` is committed.
3. **The assistant never places real-money bets itself** and never bypasses Cloudflare or other bot protection (no cf_clearance cookies, no browser impersonation). Real bets go out only from the owner's own Stake tab via the Chrome extension, only when the owner has switched Execution on, and only within the caps in `.env`.
4. Money limits: `STAKE_APPROVAL_ABOVE` (₹3,000 in the owner's `.env`; bets above it always wait for a click, even in Auto; `stake.default_approval_above` = ₹1,000 when missing). `STAKE_MAX_BET`, `STAKE_TEST_BUDGET` and `STAKE_MAX_BETS_PER_DAY` are optional: **the owner removed all three on 2026-12-05**, so real stakes are capped only by the Stake wallet (and each strategy's max stake). A value that isn't a number blocks every real bet. Cash-outs only happen on the owner's click.
5. API-Football: Pro until 2027-01-04, used by the collector within its daily limit. The owner won't renew and can't spend
   more on football data; after that the free plan allows about 100 requests a day.

### Status
| Area | State | Where |
|---|---|---|
| Docker Postgres 17 on `localhost:5433` | ✅ working | `docker-compose.yml` |
| Results + odds 2015/16 to now, 10 leagues (43.8k matches, 1.24M quotes) | ✅ | `backend/ingestion/fdcuk.py`, CLI `import-fdcuk` |
| Upcoming fixtures (next days) | ✅ | CLI `import-fixtures` |
| Upcoming matches weeks ahead from ESPN's schedule | ✅ | `backend/scraping/loaders.py` |
| API-Football 2024/25 fixtures + team matching (199/200 automatic) | ✅ | `backend/ingestion/api_football_sync.py` |
| Identity resolution (teams matched across providers by shared results) + review page | ✅ | `backend/identity/team_resolver.py` |
| Odds-free models: Elo, Dixon-Coles, blend; weekly walk-forward backtest 2018 to now | ✅ (comparison models; the ML ensemble bets) | `backend/models/`, CLI `backtest`, `predict` |
| Scrapy ESPN spider: lineups, substitution minutes, events, team stats; Scraper page | ✅ always on | `backend/scraping/` |
| Stake Chrome extension (balance, Learn mode, places approved bets) | ✅ real slips go out by themselves (35 placed by 2026-12-25) | `extension/`, Stake page |
| Stake fixtures parsed and linked to our matches | ✅ (21/30 linked on first capture; La Liga waits for the backfill) | `backend/execution/stake_parse.py`, `stake_link.py` |
| Strategies, compounding (reinvest %), paper/approve/auto, Overview controls, Bet ledger | ✅ (6 strategies on: Compounder real on Auto, 5 on paper) | `backend/strategies/`, `backend/api/routes_strategies.py`, Overview + Bet ledger pages |
| Automation loop in the API: every 15 min settle + strategy bets; every 6 h fixtures + predictions | ✅ | `backend/automation.py` |
| Betting upgrades: confidence band per strategy, multi strategies (2–6 legs), approval threshold, In-play card (estimated total payout), Your Stake bets with cash-out | ✅ built; **needs three Learn-mode captures** (learned and verified: 4 own bets, ₹254.98 potential payout shown) | `backend/strategies/core.py`, `backend/execution/orders.py`, `routes_stake.py`, extension v0.1.2 |
| **Trained ML models**: a regression on chances created (since 2026-12-25 the best, see "A better model" below), XGBoost (CUDA) + residual neural net (PyTorch CUDA), each global + per-league fine-tuned + "auto" (best per league), and the ensemble of the ones that help; Training page with live loss curves | ✅ (see "ML models" below) | `backend/models/regression.py`, `chances.py`, `features.py`, `ml.py`, `backend/training.py`, Training page |
| **Free-plan API collector**: on/off switch per provider, daily budgets, quota meters, persistent queue | ✅ running: API-Football (injuries, then xG per match, 90 requests/day; player stats queued on hold), OpenLigaDB, TheSportsDB, football-data.org (key added 2026-11-26) | `backend/collector/`, Data sources page |
| Cross-league strength (European cups / domestic cups data) | ⏳ partly: ratings carry across divisions; Champions League matches now collected from football-data.org | |
| Player pages + player impact model (with/without), per-club per-season stats, current clubs (lineups + football-data.org squad lists) | ✅ (player vs opponent style ⏳) | `backend/models/player_stats.py`, Players page |
| 3D team style maps | ⏳ | |
| News: ESPN + 80 RSS/Atom feeds (outlets, local papers, fan sites, blogs, fantasy/team news) in 5 languages; players named in the news with out/doubtful/back; used in every match analysis and as model inputs | ✅ | `backend/scraping/`, `backend/match_news.py`, Team news page, match analysis window |
| **Every leg's result** (ours from scores, Stake's from your bet lists, mismatches flagged), Results page, selected-pick correction used by strategies | ✅ (2026-12-03) | `backend/bet_results.py`, `backend/evaluation/picks.py`, Results page |
| **Live analysis page**: animated walk-through of every Stake-linked upcoming match (data → reasons → models → correction vs Stake price → decision) | ✅ (2026-12-04) | `backend/api/routes_live.py`, `frontend/src/pages/LiveAnalysis.tsx` |
| **Bet slips page**: animated funnel from the Stake fixtures captured to each strategy's legs, why each leg was picked, why near-misses weren't; SRL games excluded explicitly; La Liga 2 linking fixed | ✅ (2026-12-04) | `backend/slips.py`, `backend/api/routes_slips.py`, `frontend/src/pages/BetSlips.tsx` |
| football-data.org match lists: fast final scores + Champions League "European games" input group | ✅ (2026-12-04) | `backend/collector/fdorg_matches.py` |
| **API-Football Pro** (until 2027-01-04): every season since 2015/16, batched match details (xG, player ratings and stats, lineups), coach histories, hourly current fixtures, final scores | ✅ back-fill **finished 2026-12-05** (3,854 requests, 0 waiting); new input groups "Player ratings" and "Coach" | `backend/collector/af_details.py`, `backend/models/extra_inputs.py` |
| **Every useful API-Football Pro endpoint** (2026-12-09): clubs and venues, rounds, standings, team season stats, every player's season stats (all pages), top scorers / assists / cards, head to head, coach and player trophies, coach histories of every club since 2015, API-Football's predictions (stored only); parsed into `af_*` tables; whole daily quota (/status), free-plan budget by itself after Pro | ✅ built; back-fill about 10k requests (1–2 days) | `backend/collector/af_season_data.py`, `engine.expand_followups`, `[collector.providers.api_football]` |
| **One desktop shortcut** (owner, 2026-12-05): starts everything, updates to the newest `main` and its packages on a fresh start, opens Stake in Chrome when the helper isn't connected; clicked while running = open / restart / stop | ✅ | `start.ps1`, `scripts/create-desktop-shortcut.ps1`, `[startup]` |
| **What API-Football has collected** page (per league × season: linked fixtures, team stats, xG, player ratings, lineups, injuries, clubs; identity problems), data checked; split-club merge; new input groups **match stats form** (kept: best held-out gain), xG form, missing key players, announced lineup | ✅ (2026-12-05) | `backend/collector/af_coverage.py`, `backend/identity/team_merge.py`, `frontend/src/pages/ApiFootballData.tsx`, `backend/models/extra_inputs.py` |
| ClubElo ratings (collector + "ClubElo ratings" input group) | ⏳ built, but api.clubelo.com didn't answer on 2026-12-04, and the input stays blank until its method is checked odds-free | `backend/collector/clubelo.py` |
| **Pattern finder + corrector**: segments where the betting model is wrong, confirmed out of time, corrector adopted per market only when it wins on held-out seasons; Patterns page | ✅ (2026-12-04; BTTS corrected, 0 patterns confirmed yet) | `backend/models/patterns.py`, `backend/patterns.py`, Patterns page |
| **The Odds API** (prices only): O/U 2.5 and BTTS market prices, Pinnacle sharp price on Live analysis, closing prices and CLV on Results; quota-aware, refreshed towards kickoff | ✅ (2026-12-04) | `backend/collector/odds_api.py`, `backend/evaluation/reference_prices.py` |
| **Edge reality check**: what bets at each claimed edge did in the backtest (closing prices), shown on Live analysis next to every price | ✅ (2026-12-04): **no edge band made money** (ml_ensemble 0–5% −4.7% … 30–50% −13%) | `backend/evaluation/edge_reality.py`, `[edge_reality]` |
| **Simple slip setup** on every strategy: total odds wanted (or number of matches), stake per slip, slips per day; the app builds the slip with the best chance by the model that reaches the odds (any market, one pick per match; value rule since 2026-12-19) (the old "Advanced settings" were removed from the dashboard; every strategy is re-set to this setup each cycle) | ✅ (2026-12-04, owner's request) | `best_chance_multi`, `likeliest_multi` in `backend/strategies/core.py`, `strategies.pick_by`, `[strategies.simple]`, `StrategyControls.tsx` |
| **Strategies made easy** (owner, 2026-12-04): every strategy shows only total odds (or matches), stake per slip and slips per day (since 2026-12-11: slips per flow and flows per day, see "Flows" below); the system sets the rest (`apply_simple_setup`). Every pick is checked by 5 models (`strategies.simple.check_models`, which may disagree since 2026-12-25). **Compounding chains**: new slips at the stake; a won slip's stake + winnings go on the next slip (`chain_from`), several chains at once. Testing tracker on each card. Stake prices now also fetched for the Total and Both Teams to Score groups | ✅ | `backend/strategies/engine.py`, `StrategyControls.tsx`, `[strategies.simple]`, `stake.price_refresh_groups` |
| **Matches and total odds together** (owner, 2026-12-04): each strategy asks for matches per slip AND total odds at most (a ceiling since 2026-12-09: "Total odds at max"); the slip is the likeliest of that many matches whose total odds stay at or under it (fewer, at least 2, when they don't fit, since 2026-12-25); 0 odds = the likeliest picks | ✅ | `best_chance_multi` in `backend/strategies/core.py`, `choose_multi` in `engine.py`, `SimpleSetup` in `StrategyControls.tsx` |
| **Self-healing training and pattern runs** (owner, 2026-12-04: "everything should be happening automatically"): a run whose process is gone (app restart, crash) no longer stays "running" and blocks retraining; the automation loop marks it failed and starts it again after `training.retry_after_failed_minutes` (30), doubling per failure in a row, capped at `retrain_every_days`. Pattern runs check their process too | ✅ | `fail_dead_training_runs`, `retry_wait` in `backend/automation.py`, `backend/patterns.py`, `tests/test_self_healing.py` |
| **App stays up by itself** (2026-12-05, "nothing is loading"): about 40 s after start-up the dashboard server died, and a client connection dropped mid-accept (WinError 64). Python 3.12's Windows event loop then closes the API's listening socket for good: the API kept running but nobody could reach it. Now (1) the API retries the accept instead (`keep_listening.install()` in `backend/api/main.py`); (2) the API and dashboard windows start their server again `startup.restart_after_seconds` (5) after it stops by itself; `stop.ps1` closes those windows first, so a stop on purpose stays stopped | ✅ | `backend/api/keep_listening.py`, `KeepRunning` in `start.ps1`, `stop.ps1`, `tests/test_keep_listening.py` |
| **A chain keeps its own mode** (owner, 2026-12-05: "follow through on all bet slips for what they are"): a won slip's winnings roll on in **that slip's** mode, not the strategy's current one. Real (Stake) slips placed before a switch to paper continue as real slips (same auto/approve), and paper wins stay paper after a switch to real; new chains use the strategy's mode. A real win rolls on only once Stake has reported its payout (`stake_result`), so the next stake is what Stake actually paid. The next real slip needs Stake execution on; since the owner removed the per-bet limit (2026-12-05) the whole real win rolls on, capped by the Stake wallet and the strategy's max stake. The Bet slips page and Autopilot say when a slip rolls on in another mode | ✅ | `chain_waiting`, `chain_awaiting_stake`, `slip_mode` in `backend/strategies/engine.py`, `_what_happens` in `backend/slips.py`, `tests/test_chain_modes.py` |
| **One log for the whole app** (owner, 2026-12-04/05: find what went wrong without asking anyone): every event from every process in the `log_events` table; Logs page with filters and a health strip; **salog** (Rust) in a normal terminal window, opened by start-up and by the Logs page | ✅ (2026-12-05) | `backend/core/eventlog.py`, `logstore.py`, `backend/api/routes_logs.py`, `frontend/src/pages/Logs.tsx`, `tools/salog/`, `salog.ps1`, `[logs]` |
| **Settings re-read safely**: a running process keeps its last good settings when `config/settings.toml` is missing or half-written for a moment (git pull, editor save); training run #8 crashed on that on 2026-12-04 | ✅ | `settings()` in `backend/core/settings.py`, `tests/test_self_healing.py` |
| **Stake helper updates itself** (v0.1.8, 2026-12-05): every heartbeat answer carries the version in `extension/manifest.json`; an older helper reloads the extension (Chrome re-reads the unpacked folder, which is `SportsAnalyzer\extension`) and then its Stake tab, once per version per `stake.helper_update_retry_minutes`. The Stake page says when a newer helper is waiting. **v0.1.8 never actually called it (code review R8, fixed in v0.1.9, 2026-12-08): reload once by hand to reach v0.1.9**; helpers before that can't update themselves either: **reload once by hand** (`chrome://extensions` → SportsAnalyzer Stake Helper → reload, or restart Chrome) | ✅ | `selfUpdate` in `extension/content.js`, `helper_latest_version` in `backend/api/routes_stake.py`, `[stake]` helper_* settings, `tests/test_helper_self_update.py` |
| **Bzzoiro Sports Data** (2026-12-10): a free provider (7,500 requests a day, key `BZZOIRO_API_KEY`) collected for every league we bet on: seasons, finished matches, each match's team stats (shots, shots inside the box, big chances, possession, passes, final-third entries, measured xG). Two new input groups, **Match stats form (Bzzoiro)** and **xG form (Bzzoiro)**, off by default; auto-selection decides. They keep going after API-Football Pro ends | ✅ built, collecting by itself (see "Bzzoiro Sports Data" below) | `backend/collector/bzzoiro.py`, `[collector.providers.bzzoiro]`, `[features] bz_stats` / `bz_xg`, `tests/test_bzzoiro.py` |
| **Flows** (owner, 2026-12-11): "Slips per day" became **Slips per flow**, the most slips one compounding flow makes before it stops and banks its winnings, plus **Flows per day**, how many new flows may start a day. Every slip knows its step (`strategy_bets.flow_step`) | ✅ (see "Flows" below) | `flows_started_today`, `_unrolled_wins`, `plan` in `backend/strategies/engine.py`, `ladder_position` in `core.py`, `[strategies.flows]`, `tests/test_flows.py` |
| **Stop everything** button (owner, 2026-12-11) at the bottom of the dashboard's sidebar: after a confirmation it stops the API, dashboard, automation, training, the Stake helper's work, the log window, the database and Docker Desktop. Start again with the desktop shortcut | ✅ (see "Stop everything" below) | `backend/api/routes_system.py`, `backend/core/shutdown.py`, `stop.ps1 -Everything`, `StopButton.tsx`, `[stop_button]` |
| **Inputs known days before kick-off** (2026-12-09, model review §3.2/§8): three new input groups from the API-Football Pro data, **squad strength** (the match-day squad rated on last season's player stats), **squad changes** (signed / gone since last season) and **last season's quality** (final table, xG, promoted / relegated). Off by default; auto-selection decides | ✅ built (see "Pre-kickoff inputs" below) | `backend/models/prekickoff.py`, `[features] squad` / `team_quality`, `tests/test_prekickoff.py` |

### Bets on most match days again (owner, 2026-12-25, night)

Owner, with the value step of the Bet slips page ("−38 chance x price - 1 of at least 0% on some selection"): "This is
still happening to all the strategies. Fix it, it is still not making any bets". That evening 41 of the 47 matches of
the next four days had a price, and only 3 or 4 had a pick with value.

**Why:** three filters on top of each other.
1. The pick correction is fitted on picks that already have value by the model's own chance, and takes 5 to 6 points off
   every chance. Asking for value *again* after it leaves almost nothing: it alone removed 43 to 45 picks.
2. A slip needed **exactly** the strategy's 3 matches, and three such picks were 17.8 total odds (limits: 15 and 4.5).
3. Real slips also need every model to agree, and at most 3.0 odds a match: the Compounder's 4 value picks failed on that.

**Now a slip is looked for in steps**, each only when the one before finds none (`plan`, `choose_multi`,
`own_value_slip` in `backend/strategies/engine.py`; all in `[strategies.simple]`):
1. the strategy's number of matches, value after the correction on every leg (as before);
2. fewer matches, down to `min_legs` (2), with the same value (`fewer_matches`);
3. two matches with value by the **model's own chance**, before the correction (`own_value_step`, `min_leg_own_value`).
   The chance shown is still the corrected one, so such a slip openly shows a negative value.

The step to 3 never happens in only-very-sure mode. Odds limits, stakes and flows are unchanged. Bet
slips says which step a slip came from. **To undo:** switch off `own_value_step` and `fewer_matches` on the Settings page.

**What it costs** (seasons 2020/21 on, the new model's held-out chances, average prices, each match used once; "worth" =
price taken x the closing chance with the margin removed − 1, see the next section):

| Limits | Rule | Slips a week | Match days with a bet | Worth per slip |
|---|---|---|---|---|
| Compounder (4.5 total, 3.0 a match) | step 1 only, all models agree (until now) | 0.2 | 3% | −6.2% ±2.8 |
| | all three steps, all models agree | 9.1 | 70% | −6.8% ±0.3 |
| | **all three steps, without that rule (now)** | **12.2** | **84%** | **−5.6% ±0.3** |
| Paper (15 total, 6.0 a match) | step 1 only (until now) | 3.0 | 35% | −6.9% ±0.8 |
| | **all three steps (now)** | **21.4** | **88%** | **−7.7% ±0.2** |

So the strategies bet again at about the same loss per slip: **no rule makes money yet**, and more slips means more of
that loss (for the Compounder about 6% of what it stakes). Also tried, all worse or no better (Compounder's limits without
the agreement rule, −5.6% to beat): 3 matches in the last step −6.2%, the best value instead of the best chance −6.6%, no
value rule at all −8.6%; a floor on the value left after the correction (−10%, −7.5%, −5%) gains 0.3 to 0.5 points and
costs 7 to 23 points of the match days.

**Not covered by that test:** both teams score (no past prices), which is often in the new slips. In the app's own settled
picks "yes" won 60.6% where the model's own chance said 60.4% and the corrected one 54.7% (109 picks). By kind of value,
the settled picks were worth −6.8% ±2.3 (after the correction, 16), −4.2% ±1.4 (own chance only, 52) and −6.3% ±0.6 (none,
113) at the close: few, and mostly the old model's. The Performance report keeps this up to date under **"Which value did
the picks have?"**.

**The agreement rule of real slips is off** (same night; the owner left the choice to the assistant: "Do whatever you feel is
best"). Real slips skipped a pick when another model was more than 10 points less sure. In all eight groups tested (1X2 and
over/under, by the value left after the correction) the skipped picks were worth 0.8 to 2.5 points *more* at the close than
the kept ones. The Bet slips page still says when models disagree, and the Performance report keeps comparing both kinds.
**To undo:** `strategies.simple.real_max_disagreement = 0.10`.

**Also tested: confirmed line-ups** (API-Football; 27,548 matches, held-out seasons 2021 to 2026): the starters' form,
goals and shots, how settled the eleven is, and the keeper. The chances get 0.0004 to 0.0005 better [0.0001, 0.0009],
about a twentieth of the gap to the closing price. Next to the closing price they add nothing (1X2 −0.0002 ±0.0005,
over/under +0.0001 ±0.0004): line-ups come out an hour before kick-off and the price has them by then. **Not built.**

Tests: `tests/test_slip_steps.py`, `tests/test_slip_value_rule.py`.

### A better model from data we already had, and the betting rule checked (2026-12-25)

Owner: "decide on what metrics to use for the betting ... go through the model trainings and analytics and formulas ...
consider all the data you already have ... make better utilization of whatever resources you have".

**1. Chances created** (`backend/models/chances.py`). The models learned mostly from goals, which are few and partly luck.
We had shots on target, big chances and measured xG for most matches, but only as extra inputs. Now they become one number
per side and match: what its chances were worth in goals. What a shot on target and a big chance are worth is learned from
our own results, for each season from earlier seasons only. The models use 70% of that number and 30% of the goals scored
(`features.chances`). Two things rest on it:
- **Team ratings at three speeds** (`features.created_ratings`): normal, long run and lately, next to the older ones.
- **Dixon-Coles** fits its attack and defence strengths on it (the low-score correction still comes from real scores).

**2. A simple model beats the big ones** (`backend/models/regression.py`, name `reg`, "Regression"). Two regressions on every
input, firmly held back (ridge), averaged: one goes straight to the chances, the other to each side's goals and from there
to the chances. It trains in seconds on the processor. Same inputs, 28,446 matches from 2019/20 on, every season predicted
from earlier ones only; log loss, lower is better:

| Model | 1X2 | Over/under 2.5 | Both teams score |
|---|---|---|---|
| **Regression (new)** | **1.0169** | **0.6761** | **0.6847** |
| ML ensemble until now (XGBoost + neural net) | 1.0195 | 0.6776 | 0.6853 |
| XGBoost with the new ratings | 1.0200 | 0.6784 | 0.6857 |
| Eight neural nets with the new ratings (GPU) | 1.0191 | 0.6773 | 0.6855 |
| A network that reads each team's match history in order (GPU, 16 variants averaged) | 1.0196 | 0.6795 | 0.6865 |
| Dixon-Coles until now / on chances created | 1.0272 / 1.0254 | 0.6845 / 0.6793 | 0.6906 / 0.6869 |

- **The gain is clear:** 0.0017 a match averaged over the three markets [0.0012, 0.0022], and 0.0014 [0.0007, 0.0021] on
  the seasons since 2023, whose results set none of its settings. An input group counts from 0.0003.
- XGBoost and the neural net are still trained. The ML ensemble (the betting model) keeps a model only while it makes the
  ensemble better, which each training run decides. In these seasons that left the regression alone.
- **Live since run 22 (25 December, 26 minutes).** On the app's own back-test, 32,314 matches from 2018/19 on, the ensemble
  went from 1.0187 / 0.6776 / 0.6853 to **1.0160 / 0.6761 / 0.6846**. It kept only the regression, whose tuning kept the
  settings as they were. The new ratings also helped the neural net (1.0194 to 1.0175 on 1X2), XGBoost (1.0207 to 1.0191),
  Dixon-Coles (1.0261 to 1.0245) and the blend (1.0245 to 1.0227). **Run 23** an hour later, with the faster code below and
  without choosing inputs or tuning, gave the same scores in 11 minutes and is the one live now. (Run 21 took 80: 50 for
  choosing inputs and tuning, 30 for the rest, which now takes 10. Part of that may be a freer computer at night.)
- Every page shows the new model, and "why" on Live analysis and Bet slips now explains the model that bets. A training run
  also saves the inputs these reasons are worked out from. Until then only the prediction refresh did, so after run 22, the
  first with the new ratings, the reasons failed until the next refresh.
- Its settings tune themselves like the others' (`[tuning.space.reg]`), on the processor.

**What it is worth against the prices:** on 1X2 still nothing the prices don't know already. On over/under it now adds a
little to the early price (weight 0.23 ±0.14 next to the price, 0.11 ±0.12 before), nothing to the closing price.

**3. The betting rule: kept, now with a reason.** Wins and losses are too noisy to choose a rule by, so rules were compared
by the **value of the price taken against the closing price**, margin removed. One slip a day, 2020-2026, average
bookmaker prices, value at 0%+ by the corrected chance unless noted; loss per slip:

| Rule | 2 matches, odds up to 3.0 | 3 matches, odds up to 4.5 (Compounder) |
|---|---|---|
| **Value on every leg, then the best chance (in use)** | **-3.1% ±0.7 (377 slips)** | **-5.2% ±1.3 (203)** |
| The same, higher odds preferred | -3.2% (375) | -5.1% (202) |
| Value by the uncorrected chance | -3.7% (872) | -5.6% (587) |
| No value rule | -4.7% (1,363) | -7.4% (1,219) |
| The rule in use, with the old model | -4.4% ±1.5 (110) | -6.2% ±4.5 (21) |

- **The app now shows this measure** (Performance report, "worth at the closing price", with its range): for the pretend
  value bets by claimed edge, price, market and league, and for every strategy's slips. It needs about 16 bets to show a
  3% return; wins and losses need about 13,000. **First reading, all with the old model:** the pretend value bets were
  worth -7.3% [-8.1, -6.4] (212 bets), as much at a claimed edge of 5-10% as at 20-50%. Real slips -15.8% [-22.8, -8.7]
  (8 with a closing price for every match), paper -15.8% [-18.6, -13.0] (39 different ones); all but 3 of them are from
  before every leg needed value (19 December). More matches cost more here too: paper slips with 3 matches were worth
  -13.7% (29), with 4 matches -24.9% (8). The Results and Live pages now remove the margin the same way as the model
  comparisons (`evaluation.margin_method`).
- **Nothing beats the rule in use, and no rule makes a profit** at average prices. The better model helps (a smaller loss
  and more slips that pass), and so do **fewer matches a slip**: a third match costs about 2 points.
- **The picks that pass are still too optimistic**, at odds up to 3.0: 1X2 says 51.2% and 47.2% win (4.0 ±3.4 points; 5.9
  before), over/under says 59.6% and 55.1% win (4.5 ±2.0; 2.8 ±3.3 before, on far fewer picks). Against the closing price
  a passing leg now loses 1.7% in 1X2 (2.8% before) and 2.6% in over/under (3.2%). See also the sections below.

**4. The computer.**
- **The prediction refresh runs in a process of its own**, at low priority (`backend/refresh.py`). It ran inside the API, 7
  minutes in the median and 14 at most, five times a day, and every page was slow meanwhile. The player inputs also take
  28 seconds instead of 95, with exactly the same numbers. Pages read the players table from its file and never build it.
- **An automatic training run waits while the computer is busy**: a game or another program on the graphics card, or little
  memory free (`training.wait`), at most `longest_days` past the weekly date. The Overview ("Learning from results") says
  what it waits for. Training and pattern runs have low priority too. The Start button never waits.
- **Matrix calculations use one processor thread** (`background.matrix_threads`, `backend/__init__.py`), not all 12, which
  mostly waited for each other. A fit of the regression takes 2.4 seconds instead of about 13, though it is now solved
  exactly (its chances were up to 0.5 points off, 0.08 on average). A tuning try takes 4 seconds instead of about 26, a
  Dixon-Coles fit 19 milliseconds instead of 33.
- **The GPU** trains XGBoost and the neural nets. The new model doesn't need it, and the larger GPU models tried so far
  predicted unseen seasons worse, so nothing found yet is worth running on it between training runs.

**5. Rows lost while storing: the cause found** (`backend/core/eventloop.py`). Run 22 logged once more that a back-test was
stored 203 rows short, as in ML 14 of the model review ("cause not found"). Python has two ways to drive connections on
Windows, and the older one forgets a packet when the connection is busy, without an error. Training, the prediction refresh,
the pattern search, the scraper and the command line all used it; the API never did.
- **Shown:** on a test table 7 of 800 writes of 3,000 rows lost 204 rows each, and none of 800 on the other way.
- **Fixed:** all of them now start with `eventloop.run(...)`. **Never start database work with a bare `asyncio.run(...)`**; a
  test checks that nobody does.
- **Checked for real:** training run 23, a prediction refresh, a news scrape and the command line on the new code; every
  back-test was stored in full at the first attempt.
- **No harm left:** every back-test was counted when stored and written again if short, and all eleven are complete, as are
  the live chances and the clubs of all 13,998 players. The other changes those programs make in bulk are marks (scraped
  item loaded, club or match linked, pattern still holds): a lost one is set again by the next run.

**Tested and not used:** the other collected data groups on top of the new model (nothing or worse), averaging the regression
with XGBoost or the nets (slightly worse) or with the match-history network (0.0000 ±0.0004), ranking picks by value, Kelly
share or a mix (none better than the best chance), counting old matches less (half-lives of 2 to 16 years: worse or the
same), and boosted trees that start from the regression's chances and only learn what it misses (worse from the first
rounds on). That last one says the regression already takes what these inputs hold: a better model needs new information,
not a bigger model.

Tests: `tests/test_chances_and_regression.py`, `tests/test_refresh_process.py`, `tests/test_training_store.py`,
`tests/test_eventloop.py`.

### The correction is refitted before strategies bet (2026-12-24, night)

Found while checking what the pick correction does when the models change. A training run replaces two things at once: the
model's chances for upcoming matches, and the back-test the correction is learned from. The correction did refit itself,
but in the forward-test step, which comes after the strategies in every cycle. So the first cycle after a training run bet
on the new chances with the previous run's correction.

- **Seen:** after run 19 (19 December) strategies ran at 07:42:03 UTC and the correction was refitted at 07:42:16. No slip
  was built in that cycle, and the correction had moved only about 0.2 points. After runs 20 and 21 it was refitted
  outside the loop in time, so real slip #245 had the right one.
- **Why it matters:** after a bigger change to the models the old correction would be 2 to 3.5 points off for every 3 points
  the model's chances moved, for one cycle, real slips included.

**Fixed** (`fresh_correction` in `backend/strategies/engine.py`, `refresh` in `backend/evaluation/picks.py`): every strategy
cycle, also from the "Run cycle now" button, refits the correction before any strategy plans a bet, if something it rests
on has changed: a settled pick, a new back-test run, a `[picks]` or `[forward]` setting, or a start of the app (new code).

- **If that refit fails**, no strategy bets while the stored correction belongs to a replaced back-test. The Autopilot page
  says why, and the next cycle tries again. What was settled in that cycle stays settled.
- **Faster:** asking takes under half a second. Before, every cycle read the back-test's 31,000 picks (10 to 14 seconds),
  and 189 of the 201 checks in the log found nothing new.
- The value rule, the odds and agreement limits and the bet sizes are as they were. No new settings.
- **Tried on a real retrain** (training run 22, 25 December, without saving anything; the app was off): the new back-test
  was noticed and the refit took 8 seconds. The correction stayed on, and chances of 40-60% moved by 0.1-0.2 points.
- **Closed on 25 December:** a cycle that fell in the half minute between a training run storing its new back-test and its new
  live chances (about 1 run in 25) still paired the old chances with the new correction. Both now change in one step
  (`_train` in `backend/training.py`, `tests/test_training_store.py`).

Tests: `tests/test_correction_before_betting.py`.

### Both teams score: the correction had learned from the wrong bets (2026-12-24, night)

Found while checking the live pages after the test in the next section. Of the 39 legs bet since the value rule went live
(19 December), 23 were "both teams score", and there the correction did the opposite of its job: it raised high chances
(60% became 61%, 65% became 68%, 70% became 74%). Real slip #245 (22 December, ₹4.59, two matches on 26 December) holds
Hull v Liverpool at 1.65. The model's own 60.0% makes that -1% value; "corrected" to 61.0% it passed as +0.6%.

**Why:** this market has no old prices, so no back-test picks. Its correction rested on 121 of our own bet legs, and:
- 107 of them were never value picks: they were bet as the likeliest, before the value rule. Such legs win about as often
  as the model says (59% said, 61% won), which says nothing about picks chosen for value. The other 14 said 58%, won 43%.
- each leg counted ten times (`picks.live_weight`), which is meant to stop 31,000 back-test picks drowning the live ones.

**Fixed** (`backend/evaluation/picks.py`), only in markets without back-test picks: a leg teaches the correction only if it
was a value pick, by the forward test's own rule (`forward.value_min_edge`), and it counts once. With 14 legs left, this
market mostly borrows what 1X2 and over/under value picks taught: 60% becomes 50%, 70% becomes 61%. No new settings.

| Both teams score, picks that pass the value rule | Old: said / won | Return a leg | New: said / won | Return a leg |
|---|---|---|---|---|
| Past seasons, 5% bookmaker margin | 53.1% / 49.3% (7,582) | -2.3% ±2.4 | 43.3% / 40.1% (347) | -2.2% ±13.0 |
| Past seasons, 7.5% margin | 53.5% / 48.2% (5,078) | -5.4% ±2.7 | 42.9% / 37.9% (206) | -7.9% ±17.2 |
| Stake's own prices since 12 December, 9 models | 60.5% / 52.9% (749) | -9.3% ±13.2 | only 6 picks left | |

(Past seasons: 28,442 back-test matches at prices worked out from the 1X2 and over/under odds, which only choose and score
the picks here. Stake row: fitted on picks before 12 December, scored on the later ones.)

- **The gain is that over-claimed picks stop passing.** The few that still pass are within their range (3.3 ±5.0 and
  5.0 ±6.6 points below the claim), but that is too few to call the new chance proven.
- **It leans strict:** on all value picks of past seasons it says 39.3% where 43.5% won (the old one said 46.0%). At
  Stake's real prices it was closer: 43.9% said, 42.3% ±12.7 won (old: 53.5%).
- 1X2 and over/under chances move by less than 1 point (0.2 on average). The app's own check on live picks still passes
  (log loss 0.0137 better than the raw chance; 0.0126 before).
- **Fewer slips, real and paper.** On the 308 finished matches with Stake prices, 40 selections passed every real-money
  rule with the old correction and 6 pass now; the 34 that went were all both teams score, and none is newly allowed.
  Paper: 126 before, 61 now. Slip #245 stays as placed.

**Tested and not done:** the same rule for 1X2 and over/under. It made over/under stricter (5,705 passing picks in past
seasons became 2,031) but not more honest (6.1 points over-claimed became 6.6). It would also have let 538 picks past the
10-point agreement rule for real slips that it blocks today, because the betting model moves closer to the others.

Tests: `tests/test_bet_results.py` (legs without value never turn a pick into value), `tests/test_pick_selection_offsets.py`.

### Can the pick correction be made honest on the picks that pass? Tested: no (2026-12-24, night)

Strategies bet only picks whose corrected chance x price - 1 is at least 0. In past seasons those picks won less often
than the corrected chance says, so "0%+ value on every leg" was on average a losing leg. Several fixes were tested.
**None works in 1X2 and over/under, so nothing changed there.** This section is here so nobody tries the same again.

**How:** the stored back-test (`ml_ensemble`, 32,314 matches, football-data.co.uk's prices, odds 1.2-6.0). Each season
from 2019/20 on was scored by a correction fitted on earlier seasons only. Fixes were compared on 2019-2022, then
confirmed on 2023-2026. ± is the 95% range. Both teams score has no back-test prices: see the section above.

| Picks that pass | 1X2: said / won | Return a leg | Over/under: said / won | Return a leg |
|---|---|---|---|---|
| Today's correction | 33.0% / 28.5% (3,210) | -7.6% ±5.2 | 44.7% / 37.2% (1,469) | -12.6% ±5.9 |
| Plus an offset fitted on the passing picks | 34.1% / 28.2% (616) | -12.2% ±11.8 | 43.1% / 35.0% (460) | -13.9% ±11.0 |
| The same, repeated until it settles | only 11 picks left | | 41.2% / 32.0% (244) | -19.6% ±15.2 |

- At the real limit (odds up to 3.0) today's correction said 49.1% and 43.5% won in 1X2, 47.2% and 40.0% in over/under.
  (The 1X2 figures of the section below, 46.6% and 37.2%, came from a slice that wasn't written down.)
- **All 16 season-and-market groups** since 2019/20 lost money and won less often than said.
- **A margin on `min_leg_value`** learned from earlier seasons: none ever qualified in over/under. In 1X2 one did for
  2020-2022 only, and its picks then lost 14-20% a leg. Picks claiming 5%+ value did no better than those claiming 0%+.
- **A cap on claimed value** (0-6% only) still lost 4-10% a leg. **Our other models as a second opinion** (Dixon-Coles,
  Elo, XGBoost, neural net) changed the log loss by 0.0000.

**Why no correction can do it:** the chance never sees the price (the odds-free rule), and the value rule then takes
the matches where the price is highest for that chance. Lowering every chance only moves the line: whatever still passes
is again 5-16 points over-claimed, until almost nothing passes. On the passing picks the bookmakers' margin-free chance
was about right (1X2 28.9% for 28.5% won, over/under 39.3% for 37.2%), and next to it our own chance added nothing.
Passing needs a chance above break-even (30.7% and 42.4%). So an honest chance would let almost nothing pass.
(Bookmakers' chances were used for scoring only.)

**Live picks agree** (since 27 November): those that pass said 32.9% and 23.8% won (508 picks of all models, 157
matches). The offset scored better on those (log loss 0.014 ±0.014 lower) but 0.004 ±0.008 worse over all live picks.
The settled map was 0.107 worse than the raw chance: the app's own check (`judge`) would have switched the correction
off, and strategies would have bet on raw chances. **Don't fit `picks.fit_all` on passing picks only.**

**What it means for betting:**
- Value by the corrected chance is a filter, not a promise of profit. Expect passing legs to lose on average.
- Real slips are rare anyway: with the Compounder's settings (3 matches, legs to 3.0, total odds to 4.5) the rule would
  have allowed about 16 slips in 7½ seasons at these prices, both-teams-score left out. With the offset: none.
- The way forward is better models. **Measured again on the new one** (training run 22, the regression alone, 25 December;
  same method): a little better, same answer. Odds 1.2-6.0: 1X2 says 34.3% and 30.3% won (2,175 picks, -5.8% ±6.4 a leg),
  over/under 48.4% and 42.2% (1,530 picks, -9.5% ±5.7). Odds up to 3.0: 49.7% and 44.8%, 50.4% and 44.2%. These are
  closing prices; the section on the new model above measured it at early prices, with the same result.
- Measure it again when a retrain clearly improves the back-test. Whether real slips should pause until passing picks
  break even in past seasons is the owner's decision.

### No bets on 24 December: why, and what was fixed (2026-12-24, evening)

Owner: "No bets have been made the entire day through the application", then "make other improvements to the project if
you need" and "I accept whatever changes you want to make".

**Why nothing was bet:** the value rule (owner, 2026-12-19). The app, prices, helper, wallet and Execution were all
fine: 36 cycles ran, and no strategy had made a slip since 22 December. For real Compounder slips 136 selections had a
Stake price and none passed every rule. Five had value: three draws at 3.3, 4.1 and 4.4 (real legs may be at most 3.0)
and two "both teams score" picks where the models disagree by more than `strategies.simple.max_disagreement`.

**The rules for real money were left as they are, on purpose.** Without the value rule the best 3-match slip under 4.5
was 3.75 odds, 24% corrected chance, -10% value. In the back-test even the picks the rule allows lost about 10% a leg.

**Fixed:**
- **A paper win held up real ones.** Won slips rolled on oldest first, paper and real alike. Paper win #186 was first in
  the Compounder's queue, so every cycle planned a paper slip while six real wins (₹20.75 to bet) and new real flows
  waited. Real wins now go first while a strategy is in Approve or Auto (`roll_order` in `strategies/engine.py`, also
  used by the Flows page). It didn't cause that day's zero: the real plan had no picks either.
- **Some matches never got a Stake price.** Stake lists 10 matches per league unless told otherwise, and the
  Championship plays 12. The request now asks for `stake.price_refresh_fixture_limit`, and the Logs page warns when a
  league's list is cut off or a whole round of requests brings no answer.
- **QPR, Lyon, Real Sociedad and Celta B could never be bet.** Stake writes "Queens Park Rangers", we write "QPR", so
  their matches were never linked. Clubs are now known by every provider's name for them (`club_names`).
- **The check before a real bet was too loose.** Two names only had to look alike, so a similar neighbour or swapped
  sides could pass (19 + 19 of 443 cases replayed; it never happened with a real bet). A name must now fit its club
  better than every other club of the league (`is_club`), also when linking Stake's and The Odds API's matches.
- **An answer that leaves something out no longer wipes what we knew** (`store_parsed`): a bet list without
  tournaments had cleared a linked match's league, and such a match can't be bet.
- **Three matches that never existed.** On 15 December football-data.co.uk listed three lower-league games under the
  Championship; they stayed "waiting for a result" and made six League One clubs count as Championship clubs. Such
  fixtures are now left out (`only_this_league`), and a match without a result after
  `results.no_result_void_hours` is no longer waiting or proof of a club's league. Nothing was deleted.
- **Every new database connection took 2 seconds:** Windows tries IPv6 first for `localhost`. The app now uses
  127.0.0.1 (0.008 s) whatever `.env` says.
- **Dashboard:** strategy cards show the last check and its reason, and keep real and pretend money apart (they were
  added up); a side remark is no longer given as the reason; amounts and losses are written the same way everywhere.
  The Bet ledger's total covers every settled bet (it added up only the newest 200, so older losses were missing).
- **A page that can't be drawn loads itself again** (`ErrorBoundary.tsx`): at once, then once a minute. Just after an
  update an open page has the new code but still the old settings, and somebody had to press "Reload page".
- **Scraper log:** 182 of the last 200 warnings were Scrapy's own notices about old method signatures.

**Changed on the assistant's judgement, paper only:** paper slips may bet picks that another model disputes
(`strategies.simple.paper_max_disagreement = 1.0`); real slips kept the 10-point rule until 2026-12-25. Reason: in the back-test (32,314
matches) the picks this rule removes did no worse than the ones it keeps (1X2 up to 3.0 odds: kept -14.5% ±10, removed
+2.3% ±11). The Performance report compares both kinds under "Must every model agree?" once such slips settle. Paper
results from here on aren't directly comparable with earlier ones. Set it to 0.10 to undo.

**What the data says about the pick correction:** on picks that pass the value rule the corrected chance is still too
high (1X2: said 46.6%, won 37.2%; over/under: 47.4% and 40.0%; re-measured with ranges in the section above, and no
correction fixes it). Live legs beat the closing price 30% of the time, -1.5%
on average. So quiet days are saving money, and more bets need better chances, not looser rules.

**Tests in half a minute:** `scripts/run_tests.py` runs the suite in parts at the same time (1,534 tests in about 32 s).
New: `tests/test_no_bet_day.py`, `tests/test_club_names.py`, `test_a_paper_win_never_holds_up_real_wins`.

### Windows notification when a bet needs approval (2026-12-24)

Owner: "Add the notification" (the sidebar's count only shows while the dashboard is open).

- **What it does:** when a real bet starts waiting for a click, Windows shows "Approve a ₹3,850 bet?" with the matches,
  the payout and the decide-by time. It stays on screen until dismissed. Clicking it opens `/approvals`; it never
  approves anything itself. Several new bets at once are one notification.
- **How:** `backend/approval_alerts.py` runs in the API (not in a second, read-only API) and looks every
  `approvals.notify_check_seconds`. Each bet is told once, also across restarts (app setting `approvals_notified`).
  `backend/core/notify.py` shows it through Windows PowerShell; the text goes over as data, never in the command.
- **Also when real bets are stuck** (2026-12-25, after two waited 25 minutes unseen): approved bets that have waited
  `approvals.stuck_after_minutes` (10) while no Stake tab is open bring "2 bets are waiting for Stake", once per outage
  (`check_stuck`). It never opens Stake or sends anything itself.
- **Windows' own switch:** found off on the owner's PC, and still off on 2026-12-25 (Settings > System > Notifications), so nothing can show until
  the owner turns it on. The app only reads it. While it is off the Approvals page says so with a link to the setting,
  and a waiting bet is told as soon as it is on. Do not disturb can also hide it.
- **Test:** "Send a test" on the Approvals page (`POST /api/approvals/test-notification`).
- Switch: `[approvals] notify` in `config/settings.toml`. Tests: `tests/test_approval_alerts.py`.
- `test_emit_is_fast_even_when_the_database_is_away` failed again under load. It was a race with the log writer, not the
  time limit loosened on 2026-12-22; the writer no longer runs in that test. The app itself was right.

### Approvals page, and why every strategy ended at 0 (2026-12-24)

Owner: "Where will the approval window for the bets come? ... Make another tab for it. With a notification number on
its side if there is ever a prompt for me to respond to like its there for identity review."

- **Page `/approvals`** (sidebar, under Overview; `frontend/src/pages/Approvals.tsx`). Before, a waiting bet only
  showed in the Bets list on the Stake page, with no sign anywhere else.
  - What waits there: real bets above STAKE_APPROVAL_ABOVE (₹3,000 in .env), even in Auto mode, and every real bet of a
    strategy in Approve mode.
  - Each bet shows why it waits, its flow and slip, stake, payout and odds at Stake's price now, our chance, the legs,
    and "decide by": bets can't go out in the last `strategies.min_minutes_before_kickoff` minutes before the first
    kick-off. Soonest first. Approved bets move to "On their way to Stake".
  - Anything that would stop the bet is said before the click: a closed market, odds that fell too far, a wallet
    smaller than the stake, execution off.
- **Count in the sidebar:** the same amber number as Identity review, from `/api/stake/status` (`orders_by_status`),
  read every 10 seconds. More pages can be added to `waiting` in `App.tsx`.
- **Data:** `GET /api/approvals` (`backend/approvals.py`, read-only). It uses the helper queue's own checks
  (`order_problems`, `price_problem`). The clicks are the existing `/api/stake/orders/{id}/approve` and `/reject`.
- **Autopilot wording fixed:** a big Auto bet was reported as "sent to the Stake helper queue" while it waited for a
  click. It now says it is waiting for approval.

Owner: "All the strategies are going to 0 at the end of the bet slip generation (8th phase). Why is that happening"

- Not a fault. On 24 Dec, with every strategy set to 3 matches per slip, too few picks passed: 2 for Value singles,
  Kelly, Underdog and Value multi; 1 for Favourites; 3 for Compounder, all draws at 3.3, 4.1 and 4.4 (59.5 together,
  against its limit of 4.5). A new real Compounder flow had none: real legs may be at most 3.0.
- Where 224 Compounder selections went: 149 no value by the model, 27 lost their value in the pick correction, 29 had no
  usable price, 14 already bet, 2 where the other models disagree.
- The page now says the real reason ("only 2 matches have a pick that passes every rule ...; a slip needs 3", or the
  shortest total odds against the limit): `_short_of_a_slip` in `backend/strategies/engine.py`. No betting rule changed.

### Flows page: real money and paper apart, each strategy apart (2026-12-22, late)

Owner: "make a separation between real money and paper. Also make separation for each strategy".

- **Real money / Paper switch** at the top of `/flows` (amber when real money is chosen, as everywhere in the app;
  `?money=paper` in the address).
  - `GET /api/flows?money=real|paper`. Paper flows have no Stake record, so their own sums are checked instead: a win
    pays stake × odds, a loss pays nothing, and each roll is the sum it should be.
  - A strategy's flows stay in the money they started in: Compounder (now on Auto) still shows its 36 old paper flows
    under Paper.
- **Strategies apart:** a filter with each strategy's number of flows (`?strategy=<id>`; archived strategies are
  marked).
  - Under "All strategies" each strategy gets its own heading: its current mode, number of flows, result, money in
    play and wins waiting to roll on.
  - A strategy shows 6 flows per tab before a "Show all N" button.
  - The headline strip, tab counts and tab totals always follow the chosen money and strategy.
- **Live data (22 Dec):**
  - Real: 28 flows (Compounder 25, Value multi 3), −₹8.05.
  - Paper: 173 flows over 7 strategies, −₹95.22, which equals the plain database sum. Its 229 sums all check out
    (3 notes: early rolls from before the reinvest % was recorded).
- Tests: 4 more in `tests/test_flow_tracker.py` (paper flows built and checked, real and paper never mix, the paper
  view).

### Flows page: every real flow on Stake as a chain (2026-12-22, night)

Owner: "make a tracking system with good animations for all the flows that are there in stake ... like a chain with
each node being the previous bet and a calculation of how the flow is going ... toggle between ongoing flows and lost
flows ... accurate and show correct stake data". Choices confirmed: real Stake flows only; tabs Ongoing / Lost /
Cashed in; its own page.

- **Page:** `/flows` (sidebar, under Bet slips), `frontend/src/pages/Flows.tsx`.
  - Each flow is a card. Its chain is drawn left to right: each slip is a box (stake, the odds Stake placed it at,
    legs, result, what Stake paid) and each link shows the money that moved on, with what was kept and the sum
    (e.g. ₹1.00 + 50% of ₹4.67 = ₹3.33).
  - Ongoing flows end in a dashed box: "Slip 4, if it wins: ₹8.88 rolls on, ₹4.30 kept", or the next slip waiting
    with its place in line. Finished flows end in an end cap.
  - Clicking a slip opens its legs (scores, our result and Stake's) and every check.
  - Motion follows the step-by-step replay rules: links draw and amounts count up as a chain comes into view, a long
    chain follows the money to its latest slip, and there is a reduced-motion path.
- **Data:** `GET /api/flows` (`backend/flows.py`, read-only). It rebuilds flows from `chain_from` and uses Stake's
  own figures: the amount and odds Stake confirmed (the order's reply) and Stake's payout. Every slip and roll is
  checked, with four levels: ok, waiting for Stake, note (differs for a known reason; Stake's figure is used),
  problem.
  - On the live data (22 Dec): 28 real flows (7 ongoing, 21 lost); 130 checks, 126 match, 4 notes, 0 problems.
    The notes: three Dec 2–6 slips went in at slightly different odds than recorded, and the 6 Dec roll (#19 → #50)
    was about 53% of the profit against today's 50%.
  - Wallet change from flows: −₹8.05 (Stake paid back ₹47.02 on ₹55.07 staked). This equals the plain sum over
    Stake's records.
- **Each roll is now recorded:** new column `strategy_bets.roll` (migration `a7c9e1f3b5d7`). It holds the slip
  rolled from, its return, the reinvest % in force and the stake that was due. The engine writes it on every slip
  that rolls on a win, so later checks don't depend on today's setting.
- **Migrations at API start:** the API now runs `alembic upgrade heads` as it starts (`backend/database/migrate.py`,
  `automation.migrate_on_start`). After a self-restart onto new code (PR #127), `start.ps1` isn't involved, so a
  migration would otherwise wait for the next full start. Alembic's own `fileConfig` is skipped so the API's log
  handlers stay on.
- **Found while building it:** six real Compounder wins (₹28.33) are waiting to roll on, behind paper slip #186,
  a pretend win from Compounder's Paper days. `chain_waiting` takes the oldest result first, paper or real. Today
  no slip can be built anyway (the value rule finds no 2-match slip under 4.0), but once one can, the paper win
  goes first. Not changed; the page shows each flow's place in line.
- Tests: `tests/test_flow_tracker.py` (the owner's flow #112 to the paisa, states, every check level, the roll
  record, the view on the test DB, the route, migrations at start).

### XGBoost back in the ML ensemble; what the data says (2026-12-22, evening)

Owner: "make more improvements to the models and strategies and prediction systems if you can. But not too much.
Use the data that you have."

**Changed: the ensemble's member rule** (`choose_members` / `clearly_helps` in `backend/models/ml.py`,
`training.ensemble_min_gain` 0.001 → 0.0003). Since run 17 the ML ensemble, which every strategy bets with, was
the neural net alone. XGBoost's lift was small but clear in every run, e.g. run 20: 0.00037 [0.0001, 0.0006] on
32,240 matches. It was still under the fixed 0.001 bar. A family now stays when its lift is at least 0.0003 (the
input groups' bar) and its interval lies above zero.
- Back-test (run 20's predictions): NN alone 1X2 1.02025 / O/U 0.67765 / BTTS 0.68572; the average of the two
  1.01955 / 0.67744 / 0.68552. Weights 0.4–0.5 were the best: a plain average is fine.
- Forward test (403 settled matches, same matches per model): XGBoost 1X2 1.0279 vs NN 1.0374. Using both is
  the safer bet.
- The Training page now says why a family was left out (its lift and interval).
- **Training run 21 (2026-12-22, 1 h 20 min) kept XGBoost + neural net:** XGBoost's lift was 0.0004 [0.0001, 0.0007]
  on 32,314 matches. Ensemble back-test: 1X2 1.02025 → **1.01872**, BTTS 0.68572 → 0.68534, O/U 0.67765 → 0.67757.
  The input groups were unchanged. `models/ensemble.json` = xgb + nn. The pick correction refitted and is still
  confirmed (gain 0.0126). Training runs take about 15 minutes longer now, because input groups are tested with
  both families.

**Measured, not changed:**
- **Dixon-Coles in the ensemble:** at 20% on 1X2 it lowered the back-test 1X2 log loss to 1.01875 (the forward test
  also has it near the top). As a third equal member it wasn't a clear gain (0.00025 [−0.0001, 0.0006]), because it
  is weaker on O/U and BTTS. Doing it properly needs per-market weights, and its live predictions made in the same
  step. That's a bigger change, left for later.
- **Default model:** nothing in the forward test is clearly better than the ensemble on all three markets (every
  difference within about 1–2 standard errors). The back-test has the most data and favours the ensemble.
- **Value picks at football-data.co.uk's prices** (back-test, honest time-ordered correction): every corrected-edge
  band loses 3–11% as singles, about the bookmakers' margin. The models have no proven edge on the prices
  themselves. The value rule keeps slips away from the worst prices, but don't expect it to make money by itself.
  Nothing was changed: the only fix would use prices as inputs, which the owner's rule forbids.
- **Legs by market** (all settled legs): BTTS yes 213/334, over 96/126, home 60/104, under 57/99, away 13/25,
  BTTS no 5/17, draw 1/7. The small groups are too small to act on.

### The API loads new code by itself; checks of 2026-12-22

- **Self-restart on new code** (`backend/automation.py`, `[automation] restart_on_new_code`): while waiting between
  cycles the loop looks at the checked-out commit every minute (`new_code_check_seconds`). When it differs from the one
  the API started on, it restarts (exit code 3; the keep-running window starts it again in a few seconds), but never
  while a training or pattern run is active, and never when a package list changed (`requirements.lock`,
  `pyproject.toml`, `frontend/package*.json`): then it logs a warning that the desktop shortcut's restart is needed, so
  start.ps1 installs them. Before this, merged fixes sat unused until someone restarted the API (seen 2026-12-19). The
  dashboard already reloads itself (Vite).
- **Correction checked per kind of pick** (`picks.judge_by_source`, shown in the Overview card): fitted on the
  back-test and scored on each kind of live pick. Forward-test value picks: much more accurate (the winner's curse:
  claimed 37%, won 29%). Legs picked as the likeliest (slips before the value rule): slightly *less* accurate (raw
  57% claimed, 58% won; corrected 52%). So the correction is right for value-rule slips, which is what all strategies
  use now, and was too harsh on the old likeliest-leg slips. Not changed: making it depend on the price would make it
  learn from odds.
- **Bets since the value rule (2026-12-19 → 22):** only 3 slips (2 lost, 1 open): too few to judge. All time: real
  slips 10 won / 21 lost (−₹3.46 on ₹50.48), paper 45 / 153. Legs as singles: the likeliest legs won 65% at average odds
  1.66 (about break-even, +3.8% paper, −4.6% real); legs with value by the corrected chance won 41% of 61.
- **Checked, left as is:** real-money limits are the owner's (no per-bet/daily/total cap since 2026-12-05; above
  ₹3,000 needs a click). Compounder on auto: real legs are capped at 3.0 odds each, so a 2-match slip stays at or under
  9x whatever its 15x total. App errors of the last 10 days were all database-down moments while the PC slept; the app
  recovered each time. `test_emit_is_fast_even_when_the_database_is_away` no longer fails under load (it now checks that
  no connection was made; time bound 5 s).

### How results feed back into the models (2026-12-22)

The owner asked whether the models see the bets' results and learn from them continuously. They do, in three ways,
and the Overview page now shows all three in a **Learning from results** card
(`GET /api/bet-results/learning`, `backend/evaluation/learning.py`):

1. **Predictions (within the hour, new 2026-12-22).** Every prediction refresh rebuilds Elo, Dixon-Coles, form, league
   tables and "what's at stake" from every final score. Until now that happened only every 6 hours, so a strategy could
   bet on form from before the latest results. Now the automation cycle collects scores *first* and re-predicts as
   soon as `automation.refresh_after_new_results` (1) new scores are in, at most once per
   `automation.refresh_after_results_gap_minutes` (60; a refresh takes minutes).
2. **Chance correction (every 15-minute cycle).** Every settled bet leg and forward-test pick refits the pick
   correction (`backend/evaluation/picks.py`), and so does a training run; since 2026-12-24 right before strategies bet.
   Each live pick is worth `picks.live_weight` (10) back-test picks. In a market
   without back-test picks (both teams score) only legs that were value picks count, once each (since 2026-12-24). This is
   where the bets' wins and losses teach the app directly: which kinds of pick it over- or under-rates.
3. **Model training (weekly).** Every finished match is a new training row; the models retrain every
   `training.retrain_every_days` (7) or after `training.retrain_after_new_results` (200) new results. Not made more
   frequent on purpose: an input group changes only when two runs in a row agree, and runs a few days apart on
   almost the same data would agree too easily; 100 extra rows on 40,000 barely move the weights anyway.

A bet teaches the models only through its match's score; its price never becomes an input (odds-free rule).

**Honest numbers (2026-12-22):** bet *legs* win most of the time (real 39 won / 33 lost, paper 286 / 199), but slips
need every leg to win, so most *slips* lose (real 3 / 18, paper 26 / 125). The Overview card shows both.

**Seen 2026-12-22:** the PC was off from 2026-12-19 evening to 2026-12-22 16:00; the app caught up by itself on start
(64 matches waited for scores). Compounder is now on **auto** (real money) with 2 matches and up to 15 total odds,
set by the owner; its two 12–14x paper slips of 2026-12-19 were two value draws, inside those settings. Tests:
`tests/test_learning_from_results.py`.

### Paper slips may take value draws (owner, 2026-12-19)

The owner said yes, paper only: legs on **paper** slips may have odds up to `strategies.simple.paper_max_price` (6.0)
per match; **real** slips keep each strategy's own limit (3.0). `leg_max_price()` in `backend/strategies/engine.py`;
the Bet slips page shows the limit that applies. Every leg still needs value after the correction.

Effect today: only **Favourites** (3 matches, no total-odds limit) builds a slip: three draws, 45x odds, 2.5% chance,
+15% value by the corrected chances. Compounder (2 matches, ≤3.0), Kelly value (≤8), Underdog value (≤6) and Value
multi (≤20) still bet nothing, because three value draws come to about 40–50x: their own total-odds limits, which
were left as set. Watch these draw slips on paper before letting draws into real slips. Tests:
`tests/test_paper_odds_limit.py`.

### Training run 20 and what is live (2026-12-19, afternoon)

- **Run 20** (started by hand so the new inputs were tested at once; 63 min on the GPU) **kept "What's at stake"**:
  gain 0.00089 log loss [0.0002, 0.0016], clear of chance (af_stats +0.0010 kept; af_players kept until the next run
  agrees; players and squad changes helped this time but wait for a second run). Live inputs now: stakes, af_stats,
  af_players. The ensemble is still the neural net alone (XGBoost adds 0.0004, under the 0.001 bar).
- **Back-test of the betting model, run 19 → run 20:** 1X2 1.02052 → 1.02025, O/U 2.5 0.67813 → 0.67765, BTTS
  0.68589 → 0.68572 (32,240 matches). Small overall, as expected: the stakes inputs matter mostly in the last rounds.
- **The API had been running since 11:39 without reloading**, so the value rule (#122) and the new correction (#123)
  were not live yet. It was stopped and its keep-running window started it again with the new code (14:25), and the
  correction was refitted (Results page refresh): offsets draw +0.17, home −0.07, away −0.12, over +0.06, under −0.04
  (logit); its live check improved from 0.0061 to 0.0082 log loss gained. **After a `git pull` the API must be
  restarted for backend changes to take effect** (the desktop shortcut's [R], or stop its process: the window starts
  it again). *Fixed 2026-12-22: it now restarts itself (next section).*
- **Today:** 5–7 selections have value after the correction, **all draws** (3.3–5.2 odds, +1% to +24% value), and
  every one fails the strategies' odds per match (1.2–3.0, `strategies.simple.default_max_price`), so no slip. Draws
  are where the models' value picks were most honest (back-test: 3 points over-claimed against 6 for home and away;
  forward test: 27% claimed, 27% won, +12.6% at the market price over 758 picks of 10 models). Whether to let draws
  in (a higher odds limit per match) was the owner's call: yes, on paper only (section above).

### Bets won and lost so far, and a fairer pick correction (2026-12-19)

**Won and lost up to 2026-12-19** (settled only; void and open left out):

| What | Won | Lost | Hit rate | Money |
|---|---|---|---|---|
| Real slips (Stake, ₹1 tests) | 3 | 18 | 14% | −₹15.16 on ₹28.00 |
| Paper slips | 26 | 125 | 17% | −₹52.32 on ₹235.22 |
| Real legs (inside slips) | 39 | 31 | 56% | |
| Paper legs | 286 | 199 | 59% | |
| Forward test (10 models, value + favourite picks, 1 unit, no money) | 2,321 | 3,414 | 40% | value picks about break-even (ml_ensemble 0.0%, XGBoost +2.3%); favourites −10% to −15% |

Slips lose because they are multis of 3–4 legs (3 legs: 22 of 117 won; 4 legs: 5 of 44), and until today they took
the likeliest legs with no value rule. By leg: Over/Under legs did best (Overs won 74%, Unders 58%; +10% and +14% per
leg at the leg's price), home wins and both-teams-score yes did worst (−9.5% each). In the forward test the value
picks lost almost nothing while the model's favourites lost 10–15%, which is why value is now required.

**Where the chances were off:** value picks are over-claimed (the winner's curse), and not evenly. On the back-test's
value picks (neural net) home and away wins were over-claimed by about 6 points and draws by about 3; live, draws were
honest (27% claimed, 27% won) and away wins badly over-claimed (29% claimed, 17% won). The pick correction had one map
per model and market, so it cut draws as hard as away wins.

**Changes (`backend/evaluation/picks.py`):**
- **Selection offsets**: each side of a market (home / draw / away, over / under, yes / no) gets its own offset,
  shrunk towards 0 (`picks.selection_sd`). Held out by season on the back-test's value picks it lowered the neural
  net's 1X2 log loss by 0.0006 [0.0002, 0.0011]. Fitted today: draw +0.13, home −0.05, away −0.07 (logit).
- **Live picks weigh 10x** (`picks.live_weight`): 31,000 back-test picks drowned 2,700 live ones. Fitted on the
  back-test plus the earlier live picks and scored on the later ones, weight 10 beat weight 1 on all three date splits
  tried (log loss 0.0014–0.0022 lower). Since 2026-12-24 only in markets that have back-test picks.
- On the live picks the app's own check (fitted on the back-test, scored on live) improves from 0.0060 to 0.0074
  log loss gained over the raw chance. The stored correction refits itself at the next cycle (its settings changed).

**Effect today:** the same: 1 of 370 priced selections has value and its odds are above the strategies' 3.0 limit
per match, so no slip. The models themselves have to get better; a training run was started on 2026-12-19 so the new
"What's at stake" inputs are tested now (the live inputs change only when two runs in a row agree, so the weekly run
after it decides). Tests: `tests/test_pick_selection_offsets.py`.

### Value on every slip leg (owner, 2026-12-19)

**Since 2026-12-25 this is the first step of three** (see "Bets on most match days again"): it left almost no bets.

The owner chose, after the check below, that the simple setup must **require value**: a pick goes on a slip only when
its corrected chance x Stake's price − 1 is at least `strategies.simple.min_leg_value` (0 = fair value or better).
Among those picks the best chance still decides, as before (`leg_value_floor` / `has_value_rule` in
`backend/strategies/engine.py`). It applies to every strategy (all run the simple setup) and to real and paper slips.
`-1` on the Settings page switches the rule off again. Bet slips, Value bets and Autopilot say "each leg needs 0%+
value" and, when nothing qualifies, "no slip of N matches with 0%+ value on every leg".

**What it does today** (live data, 2026-12-19, 53 upcoming matches, 370 priced selections): only 4 selections have
value after the pick correction, and none of them passes the other rules (models agree, odds per match), so **no
strategy makes a slip**. Without the rule the same strategies would have bet slips worth −17% to −41% by those
chances. The pick correction lowers every chance by 5–9 points on average (1X2 6.8, O/U 9.2, BTTS 5.0): it is fitted
on value picks, the very picks this rule selects, and it agrees with the edge reality check (no edge band made money in
the back-test). Checked on 2026-12-24: it still isn't strict enough on them (they won 4–8 points less often than it says, and no correction can fix that: see "Can the pick correction be made honest on the picks that pass?"). Slips will start again by themselves when the models
improve (the weekly retrain, new input groups) or a price is generous enough.

Watch: the live likeliest-pick legs settled so far won more often than the corrected chance in 1X2 (55% vs 47%) and
O/U (68% vs 52%); if value picks keep doing better than corrected too, the correction refits itself from them.
Tests: `tests/test_slip_value_rule.py`.

### Model and workflow check (2026-12-19)

Measured on the database, not the notes (scripts were one-off; numbers below are what to compare against later).

**Live forward test** (330 settled matches per model, 2026-11-27 to 2026-12-18; 1X2 log loss, lower is better; the
market = average closing price with the margin removed by the power method):

| Model | 1X2 | vs market [95%] | O/U 2.5 | BTTS |
|---|---|---|---|---|
| market | 1.034 | | | |
| dixon_coles / blend | 1.042 | +0.008 [−0.010, +0.026] | 0.674 | 0.674 |
| elo | 1.045 | +0.011 [−0.010, +0.032] | | |
| xgb | 1.049 | +0.014 [−0.002, +0.030] | 0.667 | 0.675 |
| **ml_ensemble** (the betting model) | 1.055 | **+0.021 [+0.004, +0.036]** | 0.668 | 0.677 |
| nn | 1.061 | +0.026 [+0.009, +0.045] | 0.667 | 0.682 |

The betting model is the only kind clearly behind the market live; Dixon-Coles is not, but the paired difference
ensemble − Dixon-Coles (+0.013 [−0.005, +0.032]) is still within chance on 330 matches. The ML models are sharper
(mean top chance 0.51 vs 0.49) and overconfident at the top live (29 matches at 70%+: 75% claimed, 52% won); draws
came in at 30% against 26% claimed. The forward-test temperature will act once its interval excludes 1.

**Back-test** (28,261 matches 2019/20 to now with closing prices): nn 1.0213 (= ml_ensemble: since the 2026-12-10
run the ensemble is the neural net alone, `data/models/ensemble.json`), xgb 1.0216, blend 1.0255, Dixon-Coles 1.0271,
Elo 1.0283, market 1.0066. Calibration is fine (best temperature 1.01–1.02). Findings:
- **End of season** (fixed, see below): every model's gap to the market doubles in a season's last three rounds:
  0.030 [0.021, 0.039] against 0.013 elsewhere (rounds left 0–2: 0.029–0.031, 4–7: 0.007–0.013); in May alone 0.032.
  Late in the season, with only the away side still playing for something, away sides won 44% against 32% claimed
  and home sides 33% against 42%; with neither side, 60% went over 2.5 goals against 52% claimed.
- **This season** (2026/27) is the hardest so far: gap 0.021 against about 0.014 in earlier seasons; 2.89 goals a
  game, the most in our data. Dixon-Coles under-predicts Over 2.5 in every league (about 1.5 points), which only
  affects the `blend` and the Dixon-Coles check on slips.
- **Dixon-Coles in the ensemble**: picked season by season it would weigh 0.3 (1X2) and 0.2 (O/U, BTTS) and gain
  0.0006 / 0.0002 / 0.0003 log loss: below the ensemble's 0.001 bar, so not added.

**Bets** (Bet ledger, 555 settled legs): the model's raw chance on chosen legs runs about 5 points above how often
they won; the corrected chance (`p_used`) is close. **By the app's own corrected chances every strategy's slips are
expected to lose 25–37% of the stake per slip** (Compounder −36%, Favourites −37%, Kelly value −26%, Value multi
−25%): the simple setup took the likeliest legs under the odds ceiling with no value rule, each leg is about −11% to
−19% by the corrected chance, and a multi multiplies them. Real slips: 21 settled, −₹15.16 on ₹28; paper: 151
settled, −₹52.32 on ₹235. The owner then chose to require value on every leg (see above).

**New: "What's at stake" input group** (`stakes`, `backend/models/stakes.py`, off by default; the weekly retrain's
auto-selection tests it like every other group). Each side's league table before the match, from our own results on
earlier days only (never odds): share of games left, points needed to reach the next line that matters and the
cushion over the one below (shares of the points still to play, capped), whether it still plays for anything, and per
match who still plays for something / neither. The lines per league (title, Champions League, Europe, promotion,
play-offs, relegation; negative = from the bottom) are `features.stakes.lines`. Tested season by season on top of
the back-test chances, two of these inputs lowered 1X2 log loss by 0.0007 overall [0.00025, 0.0012] and by
0.006–0.007 in late-season matches, the same for nn, XGBoost and Dixon-Coles. Two pattern-finder facets
(`motivation`, `dead_rubber`) let the pattern corrector use it as well, whether or not the models take the group.
Live analysis names the inputs under "What's at stake". Tests: `tests/test_stakes.py`.

### More leagues: added, then taken out the same day (2026-12-12)

**Owner's rule:** a league is added only if it has no news or history of match-fixing or betting manipulation.
Five leagues were picked on data coverage (Eredivisie, Primeira Liga, Belgian Pro League, Scottish Premiership,
Süper Lig) and added in PR #114. Then the rule was applied, and none of them passed:
- **Süper Lig:** the 2025 referee betting scandal (152 referees betting, players betting on their own teams, criminal
  match-fixing probe) and the 2011 fixing scandal.
- **Belgian Pro League:** Operation Clean Hands, 2018 (an agent with KV Mechelen board members fixing late-season
  2017-18 matches; a referee charged).
- **Primeira Liga:** Apito Dourado (referee bribery), and corruption charges against Benfica officials over
  2016-19 matches.
- **Eredivisie:** a confirmed attempted fix (2016), a spot-fixing probe (2021), and players betting on their own
  competitions (2023).
- **Scottish Premiership:** the 2010 Motherwell v Hearts betting case, and a 2020 police probe at a top-flight club.

They were taken out of settings the same day. What the collectors had fetched for them (one season of API-Football
lists, some Bzzoiro events, 39 upcoming fixtures) was removed or left unused; nothing was predicted or bet.

Note for the owner: the original ten have old cases too (Calciopoli 2006 and the 2011-12 betting scandal in Italy,
the Hoyzer referee case 2005 in Germany, Osasuna 2013-14 in Spain). They stay as decided on 2026-12-04.

**Kept, for any league added later:**
- `paper_until_proven = true` on a `[[leagues]]` entry (`backend/strategies/new_leagues.py`): real-money slips leave
  it out until the strategy's model has `strategies.new_leagues.min_settled` (200) settled 1X2 predictions there
  with a closing price and isn't clearly behind those prices. Real money starts and stops by itself.
- `stake_country`: Stake's own country name where it differs from ours (Stake says "Turkiye").
- **History by itself:** the results cycle imports any league's past football-data.co.uk seasons with no matches
  yet (`results.fdcuk_first_season`, `fdcuk_history_gaps`).
- **Only leagues in settings are bet:** `upcoming_predictions` reads only competitions listed in `[[leagues]]`, so a
  league taken out is never bet, whatever is still stored for it.
- **Nationality idea (checked, not added):** the share of starters from one country, or from the club's own
  country, adds nothing over the bookmakers' closing prices (log loss 1.00051 -> 1.00061 on 12,761 later matches),
  and against plain team form it only measures club wealth. We hold no national-team data.

### Flows: slips per flow and flows per day (2026-12-11)
The owner: "When I switch on a strategy with say 15 slips per day, it will keep making 15 separate bet slips in Stake
with different matches, using up more of the money. [...] Compounder with 15 slips per day should compound the winnings
up to 15 times over until it finally stops and cashes in everything. [...] Add another field for all of them which is
the number of individual bet slip flows it can make in a day."

- **A flow** starts with one slip at the **stake per slip**. When a slip wins, its stake plus reinvest % of its winnings
  go on the next slip of the same flow (`chain_from`, as before). A loss ends the flow. After **Slips per flow** slips
  (`strategies.max_slips_per_flow`, the old `max_bets_per_day` column renamed) the flow stops: its last win is never
  staked again, the money stays in the pot / Stake wallet (`_unrolled_wins` leaves out a win with
  `flow_step >= max_slips_per_flow`). Lowering the field ends running flows at their next win; raising it lets a
  banked win roll on again.
- **Flows per day** (`strategies.max_flows_per_day`): how many new flows may start a day (`flows_started_today`: slips
  made today with `flow_step = 1`, not void). A win rolling on is never a new flow, so a flow keeps going after the day's
  flows are used up, and over midnight.
- **Every strategy kind** (all strategies run the simple setup, a chain of multis, but the code paths stay):
  - chains (`kind = "chain"`, singles or multis): as above; a chain of singles rolls one win onto one single.
  - **singles and value strategies** (flat, kelly, fixed): no rolling on, so every bet is a flow of one slip. Slips per
    flow doesn't apply; **flows per day = new bets per day**.
  - the compounding **ladder** (`kind = "compound"`, one bet at a time): a flow is a run of wins in a row; after
    slips per flow wins the ladder banks and starts again at the starting bet (`ladder_position`).
- **Steps**: `strategy_bets.flow_step` (1 = a new flow), filled in for old slips by following `chain_from`. The card's
  tracker shows flows started today, flows that won all their slips (banked), the longest flow and "slip N of its
  flow"; the Bet slips page says "slip N of at most M in its flow (the last: if it wins, everything is banked)".
- **Values chosen for the strategies that existed** (migration `e4b6d8f0a2c5`): flows per day = **1 for every
  strategy** (the complaint was many separate slips using up money, and Compounder is on Auto with real money);
  slips per flow = the old slips per day if 15 or fewer (Compounder keeps **15**, the owner's own example; Underdog
  value and Favourites 5, Value multi 3), else **5**: Value singles and Kelly value were at 100, which meant "no daily
  limit", not "roll the same money on 100 times". New strategies get `strategies.flows.default_*` (5 slips, 1 flow);
  both fields are capped by `strategies.flows.max_*` (100).
- The growth calculator's rows are the slips of one flow, and its simulated runs bank each flow after that many wins.

### Stop everything (2026-12-11)
The owner asked for "a stop button in the app to stop all the processes including Docker". **Stop everything** sits at
the bottom of the sidebar, under the Stake execution switch. It first shows what will stop and how to start again;
only "Yes, stop everything" goes ahead.
1. The API stops handing the Stake helper new bets (`/api/stake/helper/next` answers "the app is stopping") and the
   database watchdog stops restarting Docker (`backend/core/shutdown.py`, `stopping()`).
2. It waits up to `stop_button.helper_wait_seconds` (60) for a bet the helper is placing right now, so none is cut off
   half-way. One still unanswered is matched against the Stake bet list at the next start, never sent twice (R1).
3. It starts `stop.ps1 -Everything` in a minimised window of its own (through a PowerShell that exits at once, so ending
   the API's process tree doesn't end the stop window). That script:
   - ends a start-up still running (the log-on task's retries) so it can't start things again;
   - closes the API and dashboard windows first (their keep-running loop would start the server again), then anything
     left on the ports, any scrape / training / pattern run and the log window;
   - stops the database container and then Docker Desktop (`docker desktop stop`; older versions: its program is
     closed). The API, and with it the database watchdog, is gone before Docker stops.
4. The page shows "SportsAnalyzer is stopping" with how to start again. Nothing starts by itself until the owner does,
   except the log-on task at the next Windows log-on (if installed).

**Start again:** double-click the **SportsAnalyzer** desktop shortcut (or `Start SportsAnalyzer.cmd`). It starts
Docker Desktop, the database, the API and the dashboard as on any fresh start. Training that was stopped is started
again by the automation loop; open slips settle as usual. The Stake tab in Chrome can stay open: the helper simply
gets no answer while the app is off.

### Bzzoiro Sports Data: free match stats that outlast API-Football Pro (2026-12-10)
Asked to close the gap to the bookmakers, the first idea was longer xG history. Understat has been offline since
early November 2026, FBref sits behind a Cloudflare challenge (never bypassed) and Transfermarkt's licence forbids AI
use, so none of them. Of the sources in an r/sportsanalytics thread the owner found, **Bzzoiro Sports Data**
(sports.bzzoiro.com, Bzzoiro LLC) fits. Its free plan gives 7,500 requests a day with an email-only sign-up, and its
licence explicitly allows storing the data and training ML models on it. Checked on 2026-12-10 with our key:
- **All ten leagues** (league ids in `[[leagues]] bzzoiro`), seasons back to 1992/2008.
- **Team match stats** from about 2013/14 in the top divisions: shots, shots inside the box, big chances,
  possession, passes, final-third entries and more. Richer from 2017/18.
- **Measured xG** only from 2021/22 (Premier League, La Liga, Serie A, Bundesliga, about Ligue 1), 2023/24
  (Championship), 2025/26 (Serie B, 2. Bundesliga). La Liga 2 has none, and Ligue 2's is Bzzoiro's own estimate.
  So it adds **no xG history** beyond API-Football's (2022/23 on).

Why it matters anyway: API-Football's free plan doesn't cover the current season, so after Pro ends (2027-01-04)
the `af_stats` group goes blank and auto-selection drops it. That group is the only one clearly helping (+0.0011 to
+0.0012 log loss). Bzzoiro carries the same kind of form on, from its own history.

- **Collector** (`backend/collector/bzzoiro.py`, provider `bzzoiro`, on by itself via `enabled_by_default`):
  1. Each league's seasons (weekly).
  2. Pages of finished matches per season from 2015/16, newest season first. The current season is refreshed every
     6 hours.
  3. Each finished match's `/stats/`, once it has been over a day.

  Matches are linked to ours by clubs and date, with a club matched by name among that league's clubs, or learnt
  from the one match that day. 236 of 250 sampled 2023/24 matches linked; the rest were promotion play-offs we
  don't hold. Stats go into `team_match_stats` as `bz_*`, next to API-Football's `af_*`.

  Budget: 7,000 a day of the 7,500. That is about 4,000 stats requests per season of all ten leagues, so the
  2015/16–2026/27 back-fill takes about a week.
- **Inputs:**
  - `bz_stats`: `bzs_<stat>_for/against`, the stats in `features.bz_stats.stats`.
  - `bz_xg`: `bzx_xg_for/against`, `bzx_finish`, `bzx_keep`.

  Both use the same exponentially weighted form as `af_stats` / `af_xg` (`form_features` in `extra_inputs.py`).
  They read Bzzoiro's figures only, never mixed with API-Football's, which are counted their own way. Both are off by
  default; auto-selection keeps them only if they help on the held-out seasons and have live values.
- **Raw data only** (owner, 2026-12-10: no AI agents, no one else's predictions).
  - Never requested: odds, forecasts, Polymarket, AI previews, predicted lineups, player ratings, team ratings,
    projections, or their MCP / agent tools. `tests/test_bzzoiro.py` checks every path; the collector also refuses
    odds and prediction words.
  - xG is dropped for any match Bzzoiro marks as carrying its own estimate (`xg_estimated`).
- **Slow answers:** a 100-match page once took over two minutes, so pages hold 50 and requests wait up to 90 s
  (`http_timeout_seconds`). Timeouts are retried by themselves.

### Pre-kickoff inputs: squads, transfers, last season (2026-12-09)
The model review (§3.2, §8) found the models about 0.015 log loss behind the bookmakers on 1X2, most of it already
there days before kick-off. Three new input groups use what is known then, all from the API-Football Pro data that is
already collected (`backend/models/prekickoff.py`, loaded with the other API-Football inputs in `extra_inputs.py`, so
training, live predictions and the pattern finder build them the same way):
- **Squad strength** (`squad_strength`: `sq_rating`, `sq_ga90`, `sq_games`, `sq_top_tier`): the club's squad on the
  match day, rated on its `features.squad.players` most-used players' stats **last season** in our leagues
  (`af_player_seasons`). Who is in the squad: last season's players start at the club where they played most, then
  every transfer dated on or before the match day (raw `transfers`, newest list per club) and every squad list (raw
  `players/squads`, counting from the day after its first-seen `received_at`) moves them.
- **Squad changes** (`squad_change`: `sqc_in_n`, `sqc_out_n`, `sqc_net_games`, `sqc_net_quality`, `sqc_kept_share`):
  players signed and gone since the club's last match of last season (`features.squad.change_window_days` = 0) or
  over a set number of days, their games and quality last season, and the share of last season's minutes still there.
- **Last season's quality** (`team_quality`: `tq_ppg`, `tq_gd_pg`, `tq_rank_share`, `tq_venue_ppg`, `tq_xg_pg`,
  `tq_xga_pg`, `tq_ppg_prev2`, `tq_division_change`): last season's final table (`af_standings`), the season before's
  points per game, last season's xG per game (`team_match_stats`), promoted (+1) / relegated (-1).
- **Point in time:** season totals are end-of-season, so a match only uses the previous season's (and the one
  before), and only once they are final: player totals fetched after that league-season's last match (fetch times
  of the raw `players` answers), tables that API-Football updated on or after it. Transfers and squad lists only
  count up to the match day. A club whose transfer list was fetched more than `features.squad.transfers_max_age_days`
  (45) before the match has an unknown squad. **After API-Football Pro ends (2027-01-04)** the 2026/27 totals stay
  mid-season, so 2027/28 matches get blanks and auto-selection drops the groups by itself (`live_coverage`).
- **Odds rule:** the raw endpoints read (`players`, `transfers`, `players/squads`) are in
  `features.raw_input_endpoints`; nothing reads prices or API-Football's predictions.
- **Coverage on the real database (2026-12-09):** player and team season tables reach back to 2020/21 so far (the
  2015/16–2019/20 pages are still queued in the collector and fill in by themselves), so the groups have values
  from 2021/22 on: 51% of all training rows, 99–100% of the seasons auto-selection tests (2021/22–2023/24),
  100% of the 186 upcoming matches and of the last 28 days' matches (`live_coverage`).
- **Training vs live:** squad lists exist only from 2026-12-04 (one per club), so they move live rows but not past
  ones. Measured on the upcoming matches the shift is small (`sq_rating` mean change 0.003 against a spread of 0.07;
  `features.squad.use_squad_lists` turns them off). Transfers reported late by API-Football are known to training
  rows but may be missing live for up to a refresh (30 days).
- **What auto-selection decided** (run #13, 2026-12-09, seasons 2021–2023): **squad strength kept**, gain 0.00031 log loss, interval 0.00013 to 0.00049, so clear of chance. **Squad changes** (0.00017, interval includes zero) and **last season's quality** (0.00010, interval includes zero) left out. Run #13 then failed when Docker Desktop quit, so the next run puts squad strength live. Runs #14 and #15 (XGBoost test fits) agreed, so **squad strength is in the live models since run #15**. Run #16 (2026-12-09 20:05, first run with PR #101's selection with the live family, the neural net) found the opposite: squad strength −0.00055 (interval −0.00125 to 0.00015, can't be told from chance), squad changes −0.00244 (−0.00344 to −0.00145) and last season's quality −0.00146 (−0.00218 to −0.00074), both clearly worse for the net. Squad strength stays kept until a second run agrees (two-runs rule). Run #16 stopped when the PC went down overnight; the automation loop retries it by itself, and that run decides whether squad strength stays. Run #17 (2026-12-10, finished 08:27 UTC) reused run #16's selection: live models use match stats form (API-Football) and squad strength. The next run with a fresh selection decides squad strength; if the net still finds no gain, it is dropped.
- Tests: `tests/test_prekickoff.py` (point in time per group, upcoming = played, settings and firewall).

### Working through the 2026-12-06 reviews (started 2026-12-08)
Two in-depth reviews were written on 2026-12-06: `docs/code-review-2026-12-06.md` (code, security, data, platform)
and `docs/ml-model-review.md` (the models). They are the owner's reference documents: **never edit them** (on the
owner's laptop they sit untracked in the main checkout's `docs/`). The plan and progress live in
**`docs/review-phases.md`**. **One review at a time (owner, 2026-12-08):** Part A (phases 1–8) finishes the code
review first, in its "Fix first" order; Part B (phases 9–13), the model review, starts only after that. A new chat
should read that file, take the next phase marked "To do" (Part A before Part B), and update its table when done.

**Phase 1 (done 2026-12-08): the loop keeps running and the money rules stay on.**
- **L1:** the fixtures/predictions refresh and the strategies step can no longer stop a cycle: results, retrain,
  forward test, patterns, edge reality and the scraper always run. A failed refresh waits
  `automation.refresh_retry_minutes` (15), doubling per failure in a row, at most `refresh_hours`; each strategy runs
  in its own savepoint, so one that raises is rolled back, logged and shown on Autopilot ("Failed this cycle, the
  other strategies still ran"), and the rest still bet. The start-up wait is `automation.startup_delay_seconds`.
- **L2:** id lists that grow with history (every back-test match, every bet) go to Postgres as **one array
  parameter** (`backend/database/sql.py`: `any_of`, `none_of`), so retraining and the edge reality check can't hit
  asyncpg's 32,767-parameter limit (it was about 740 matches away). Use these helpers for any new query over a list
  that grows.
- **M1:** pattern run #4's `Invalid value … for dtype 'float32'` is fixed (`ensemble()` returns float64;
  `patterns.with_corrected` widens the columns), so an **adopted corrector now really changes live predictions**; a
  failure in the live step no longer marks a finished pattern run failed. README open problem 2 below is fixed.
- **R2:** the heartbeat keeps the **last good wallet reading** with its time (`balances_at`). Real slips **wait**
  (note on the strategy) when there is no reading or it is older than `strategies.sure_mode.max_wallet_age_minutes`
  (30), instead of going out with no wallet cap. "Only very sure" compares **available + stakes of open real bets**
  (`wallet_reading`, `open_real_stakes` in `backend/strategies/engine.py`) with ₹5,000, so a slip in play no longer
  switches it off.
- **R12:** the slip search's window grows by at least `strategies.simple.min_window_step` and stops after
  `max_window_rounds`; `max_over_target = 0` used to hang every cycle.
- **P1:** `cfg()` checks the settings files at most every `app.settings_recheck_seconds` (1 s): 135,000 calls (one
  Bet slips request) went from about 19.5 s to 0.07 s. A Settings page save still applies at once. This is the main
  cause of README open problem 1 below (slow Bet slips, API stalls); sharing predictions across strategies is still
  done in phase 7 (P2).
- Tests: `tests/test_review_phase1.py` (one group per finding, including a check that the old `IN` query really
  fails on Postgres with 40,000 ids).

**Ready for the end of API-Football Pro (checked 2026-12-13; Pro ends 2027-01-04, not renewed).** What the app
takes from Pro's current season, and what carries it on afterwards, measured on live data:
- *Kick-off times* of upcoming matches: ESPN's schedule (already built; every upcoming match in the next 14 days has
  an ESPN link).
- *Results*: ESPN, football-data.org and football-data.co.uk. ESPN had the final score of every finished match of
  the last 30 days except one club per league: Celta B, Dijon, M'gladbach and Bielefeld had been rejected on
  Identity review on 2026-11-25, before their opponents were linked, and a rejected link was never looked at again.
  Fixed: `team_resolver.recheck_rejected_teams` links a rejected club again when its results say so (at least
  `identity.recheck_rejected_min_results` shared results, `auto_accept` of them on one club; never by name). On
  live data all four match their club on 100% of 17 to 250 results; no other rejected club qualifies.
- *Match stats* (the live models' only extra input group today, `af_stats`): stop with Pro. Training drops a group
  whose data stops arriving (`retrain_on_stopped_groups`), and Bzzoiro's free stats (`bz_stats`) keep coming for
  every league. One limit on Bzzoiro's side: for 13 of 47 recent Segunda matches it has no shot counts at all.
- *ESPN loading had stopped altogether*: the five leagues added and taken out on 2026-12-12 left ESPN pages
  stored, and every ESPN load since crashed on them (`KeyError: 'TUR1'`). Pro still supplied results, so it
  went unnoticed; after Pro it would have stopped ESPN results and kick-off times everywhere. The loader now skips
  a league that is no longer in settings.
- *Budget*: the collector reads the plan from API-Football's /status and drops to the free plan's by itself.
- Players, line-ups, injuries and coaches are not used by the live models today; if a later run picks them, the
  same stopped-group rule takes them out again.

**Re-check of the model review (2026-12-13).** Every finding was checked again against the code, not the notes.
All 16 hold, including after later work (forward selection, tuning, new input groups). One point inside ML 5 had been
missed: the forward-test temperature adjusted 1X2 only. Now each goal market has its own temperature, by the same
rules (none in use yet: 283 matches). ML 15's question was decided on 2026-12-13: the pick correction stays (it
learns from picks that a price helped choose, but odds never enter a model; see `docs/review-phases.md`).

**Phase 13 (done 2026-12-09): the smaller items. Part B of the reviews is finished** (details in
`docs/review-phases.md`).
- **ML 14:** every store counts its rows back. A short store is written once more, and fails if it is still short. (The
  cause was found on 2026-12-25: `backend/core/eventloop.py`.)
- **ML 13:** each back-test measures how far the Over 2.5 chance is from the model's own expected goals (XGBoost
  2.9 points). The pages say the expected goals are for information; bets only use the chances.
- **ML 16:** these constants were already settings since phase 7; a test now checks they stay settings.
- **Smaller notes:**
  - the market comparison removes the margin by the power method;
  - the market is now also compared on O/U 2.5 (0.6723);
  - how-it-works records which model settings were set by hand.
- Tests: `tests/test_review_phase13.py`.

**Phase 12 (done 2026-12-09): the ensemble and the neural net** (details in `docs/review-phases.md`).
- **ML 7:** the ML ensemble now averages the *global* XGBoost and neural net models. Per-league and "auto" stay on
  the Models page for comparison.
- **ML 6:** the neural net warms its learning rate up (now 0.0003), stops on the bet markets alone and averages 3
  seeds. On one held-out season it gained 0.0018 log loss [0.0007, 0.0029] over the old setup. A family that lowers
  the ensemble's log loss by less than 0.001 is left out of it automatically, and the Training page says so.
- Takes effect at the next training run. Tests: `tests/test_review_phase12.py`.

**Phase 11 (done 2026-12-09): uncertainty on every model comparison, used in decisions** (details in
`docs/review-phases.md`).
- **ML 9:** the Models page shows every model against the betting model, per market, with a 95% interval; grey =
  can't be told from chance. The Training and Forward test pages show their intervals too.
- **ML 3:** an input group is kept only when its gain is clear of chance over 2 seeds, and the live inputs change
  only when two training runs in a row agree.
- **ML 5:** the forward-test temperature is pulled towards 1 and used only when its interval excludes 1 (today none
  does: 213 matches are too few).
- **ML 7:** a league gets its own model only when it is clearly better on all three markets.
- Tests: `tests/test_review_phase11.py`.

**Phase 10 (done 2026-12-09): the pick correction is used only when it wins out of sample** (details in
`docs/review-phases.md`).
- **ML 2:** the correction is fitted on the walk-forward back-test's value picks (33,937 before the first live pick;
  the model said 38%, they won 31%) plus the live picks, and is used only while the back-test map lowers the live
  picks' log loss by `picks.min_logloss_gain` (0.001). On the real data it does: 0.6001 → 0.5908 on 1,618 live picks.
  The Results page shows the check.
- **ML 12:** the correction is fitted on and applied to the model's own chance, before the pattern corrector and the
  temperature, so the three layers never stack on a bet.
- Tests: `tests/test_review_phase10.py`.

**Phase 9 (done 2026-12-09): model review, what Part A fixed** (details in `docs/review-phases.md`).
- ML 1, 4, 10 match the model review's fixes; ML 11's missing tests added (same-day leakage on busy Saturdays, and
  a match's inputs upcoming vs played, on the whole input build).
- **ML 8:** the app retrains at once when a group the live models use stops arriving for upcoming matches
  (`training.retrain_on_stopped_groups`), instead of predicting on blanks until the weekly run.
- **ML 15:** the odds firewall also scans the fitting code in `training.py`, `forward.py`, `evaluation/picks.py` and
  `patterns.py`; prices read for the training report may only go into `evaluate()`.
- Tests: `tests/test_review_phase9.py`.

**Phase 7 (done 2026-12-09): settings, platform and the no-hard-coded-values rule** (details in `docs/review-phases.md`).
- **Settings file:** written in one step, stale keys and default values pruned, an unreadable file set aside at
  start-up (`settings.local.json.bad`) instead of stopping the API.
- **Settings page:** whole numbers, ranges (`app.setting_ranges`) and list shapes checked; keys that need a restart
  are named.
- **Platform:** a client dropping mid-accept no longer closes the API's socket; `start.ps1`/`stop.ps1` never treat or
  kill another program on our ports; log search treats `%` and `_` as text; a team mapping can't be answered twice.
- **Constants:** the section 9 list moved to `config/settings.toml`; the settings test now also catches class
  constants, sleeps, timeouts, iteration limits and seeds. Stake helper v0.1.12 takes its timings from the app.
- **Speed (P2):** the live page's source counts are cached 5 minutes; predictions are loaded once per request or
  cycle for all strategies.
- **Tidy-up:** eight unused API routes and `Placeholder.tsx` removed; stale docs fixed.
- Tests: `tests/test_review_phase7.py`.

**Phase 6 (done 2026-12-09): ready for API-Football Pro ending** (details in `docs/review-phases.md`).
- **D2:** moved kick-offs keep being followed after Pro: a match no fresh API-Football list covers takes ESPN's
  schedule (placeholder "TBD" times ignored).
- **M3:** auto-selection drops an input group whose data no longer arrives for upcoming or recent matches; frozen
  `af_stats`/`af_xg` go blank after 2 matches without stats, coach inputs when the coach history is 3+ weeks old.
- **D6:** automatic team merges are recorded (`team_merges`) and can be split again from **Identity review**, which
  also lists unsure automatic links (e.g. Odds API names) with an unlink button; undone links stay undone.
- **D8:** an identical answer isn't stored again (`confirmed_at` says it's still current; the Odds API keeps every
  copy); old copies of hourly fixture lists are pruned; injuries and squads keep their history.
- **D9:** news loads wait for each other; bad football-data.co.uk rows are skipped and counted; silent RSS feeds are
  named on the Scraper page; an idle collector sleeps until something is due; two unused modules removed.
- Migration `b9d1f3a5c7e9` runs at the next start. Tests: `tests/test_review_phase6.py`.

**Phase 5 (done 2026-12-09): the code review's model findings** (details in `docs/review-phases.md`).
- **M2:** the `players` inputs are now the **expected XI** (most-used players minus those reported out) for played
  and upcoming matches alike; the real XI is the report-only group `players_lineup`. Live, a team no longer looks
  "at full strength" only because training saw real lineups.
- **M4:** auto-selection picks input groups on seasons **before** the latest 3, so results reported on those are
  honest (`training.auto_select_holdout_seasons`).
- **M7:** the final fit is grown again on every match with the rounds/epochs early stopping found
  (`training.refit_on_all_rows`): the current season is learned from, not only used to stop.
- **M5/M6/M8:** stoppage time no longer distorts player impact; the net feeds inputs it never saw as 0; same-day
  results no longer leak into strength ratings.
- **M9:** the forward-test correction is tested on the newest settled matches it wasn't fitted on and used only if it
  helps there. **M10:** player features build in one pass (minutes → seconds).
- **M11:** the odds firewall test also scans plain imports, `stake_outcomes`, the input loaders outside
  `backend/models`, the raw endpoints models may read (`features.raw_input_endpoints`) and stat names;
  `build_features` returns only declared columns.
- **M12:** injuries are 0 where the lists run (unknown elsewhere), two small look-aheads gone, pattern runs use the
  extra inputs, and one model failing to load no longer leaves `ml_ensemble` stale. Still open: Europa/Conference
  League inputs (to come from the API-Football collection).
- Everything applies at the next training run. Tests: `tests/test_review_phase5.py`, `tests/test_odds_firewall.py`.

**Phase 4 (done 2026-12-08): settlement and self-healing need no person** (details in `docs/review-phases.md`).
- **L3:** cancelled, abandoned and awarded matches (each source's words in `results.void_statuses`) make every pick
  on them **void**, as Stake does: a single returns its stake, a void leg counts at price 1.0 in a multi. A
  postponed match stays scheduled and is void if not played within `results.postponed_void_hours` (48); with no
  result at all after `results.no_result_void_hours` (168) paper slips, mock bets and legs are void. Real slips are
  voided here only by a void status (Stake decides the rest); a queued order on a void match is rejected. Code:
  `backend/settlement.py`.
- **L4:** a run counts as alive only if its process id belongs to a process created **before** the run started, so
  an id reused after a restart is never "alive" and Stop never kills an unrelated program (`backend/core/process.py`).
  Training runs past `training.max_hours`, and crawls past `scraper.max_hours` or silent for
  `scraper.heartbeat_stale_minutes`, are stopped and failed by the loop. Training Stop: 404 for an unknown run;
  finished runs keep their status.
- **L5:** "today" and "has it kicked off" use the kick-off time, else the league's own time zone
  (`backend/core/matchtime.py`): evening matches no longer expire about 1.5 h early on India time.
- **L6:** every automation step has a timeout (`automation.step_timeout_minutes`), every query a Postgres
  `statement_timeout` (`database.*`), and the automation and collector loops restart by themselves after an error.
- **L7/L8:** each result source runs on its own (one failing no longer stops the others); a match moved onto a date
  that already has its row is **merged** into it. A score football-data.co.uk corrects is logged (`score_changes`
  setting) and everything decided on the old score (paper slips, legs, forward test) is decided again.
- **L9:** the pick correction is fitted on and applied to the model's **untempered** chance (`bet_legs.p_untempered`),
  and the forward test undoes the temperature each run was stored with. **L10:** failed pattern runs back off.
- **L11:** 90-minute scores only (API-Football `score.fulltime`, football-data.org `regularTime`, Stake `aet`/`ap`
  never final); one live run per model; the forward snapshot writes only what changed; leg sync looks only at recent
  rows; the `results` setting is merged, not overwritten; the pick correction's check uses time-ordered folds; every
  training run refreshes the Elo, Dixon-Coles and blend back-tests.
- **D1/D7:** the collector never gives up: network errors, 429 and 5xx retry with a growing wait, failed tasks and
  "unavailable" current-season or refresh tasks are queued again by themselves; the Data sources card keeps showing
  "N failed". **D3:** a good answer and its quota count are saved before parsing; a parse failure is parsed again
  later from the stored answer, never fetched again. **D4:** API-Football's per-minute limit is a short wait, not a
  paused day. **D5:** only one process runs each background loop (Postgres advisory lock); a second copy waits.
- Database: migration `c8e0a2b4d6f8` (`start.ps1` runs it). Tests: `tests/test_review_phase4.py`.

**Phase 3 (done 2026-12-08): only the dashboard can drive the API** (details in `docs/review-phases.md`).
- **S1/S5:** the API answers only requests addressed to this computer (`app.allowed_hosts`) and refuses anything a
  browser marks as cross-site, so no website can use it, even with DNS tricks. GETs never write: dead runs are saved
  by the automation loop (`backend/core/runs.py`), starter strategies are made at start-up.
- **S2/S4:** no route hands out the Stake token any more (delete `STAKE_ACCESS_TOKEN` from `.env`: nothing uses it).
  The helper's routes need **this install's helper secret**, which the API writes into
  `extension/helper_secret.json` (git-ignored) and the extension reads from its own folder: nothing to copy or
  pair. The helper passes the Stake tab only read-only queries and the one bet request in
  `extension/allowed_operations.json`. Helper **v0.1.11** loads by itself.
- **S3:** paths, web addresses, `[startup]`, the log secret patterns and the pinned Stake requests are read-only on the
  Settings page (edit `config/settings.toml`); data files must be inside `data/`.
- **S6:** packages install from the hashed `requirements.lock` (after changing `requirements.txt`, regenerate it
  with `pip-compile --generate-hashes`). A crashing server restarts with growing waits (`[startup]`
  `restart_max_seconds`, `quick_crash_seconds`); after `rollback_after_crashes` quick crashes the API goes back to
  the last commit that started cleanly (`data/startup/good_commit`) and start-up skips the bad one.
- **S7:** wider secret filter; TheSportsDB key only at send time (migration `b5d7f9a1c3e6`); bounded query parameters
  (`app.max_rows`, `max_log_lines`, `max_days`, `logs.max_search_chars`, `logs.search_timeout_ms`).
- Tests: `tests/test_review_phase3.py`.

**Phase 2b (done 2026-12-08): the rest of the real-money path** (details in `docs/review-phases.md`).
- **R3:** right before a real bet goes out, its total price on Stake is checked: more than
  `strategies.real.max_price_drop` (5%) worse than when the slip was made stops it, and a strategy's slip must still
  pass its value and "only very sure" rules at the new price. Stake's own price for the placed bet is kept
  (`placed_price`, and the slip's price). An order **you** approved waits through problems that can clear up (a
  suspended market, a price drop) until kick-off instead of being blocked; Auto orders are blocked and planned again.
- **R4/R5:** automatic bets use the options in `[stake.bet_options]` (odds change "higher", Stake Shield off) and
  only the bet request named `stake.bet_operation`, whatever you placed by hand in Learn mode.
- **R9:** a slip you cashed out on Stake ends its chain. **R10:** real money never goes on the same Stake outcome
  from two strategies (`strategies.real.max_strategies_per_outcome`); same-setup strategies get a note.
- **R11:** real money and paper keep separate pots (a slip is sized from its own mode's pot); Resume resets the
  peak; the strategy card has a "Pause after a drop of" box (default still 100%).
- **R13:** cycle committed inside its lock plus a Postgres advisory lock; `.env` limits of `nan`/`inf`/negative block
  real bets; stakes round down to ₹0.01 (`strategies.stake_increment`), so a ₹1 win at 1.9 rolls on as ₹1.90; the
  daily counts start at midnight India time (`app.day_timezone`) and skip voided slips; a won real slip rolls on by
  our result if Stake's result hasn't come in 3 days; cash-outs go first; 1X2 prices are mapped by team name only;
  starter strategies are made once (renaming one no longer brings it back).
- Helper **v0.1.10** (loads by itself from v0.1.9): runs only on stake.com, takes orders only from a logged-in tab
  that just read the wallet, and sends your Stake user id so only your bet lists count. If Chrome still shows v0.1.8,
  reload the extension by hand once (see Phase 2a).
- Database: migration `a4c6e8f0b2d4` (`start.ps1` runs it). Tests: `tests/test_review_phase2b.py`.

**Phase 2a (done 2026-12-08): real money can't be lost or doubled** (details and file list in `docs/review-phases.md`).
- **R1:** a real order sent with no answer is now **`unknown`**, not failed: its slip stays open (never voided or rolled
  on, so a chain can't fund a second real slip from the same win) and its stake counts as money in play. Only a clear
  Stake answer decides; late and repeated answers are accepted. Unknown orders are matched to your own Stake bets
  (`backend/execution/reconcile.py`, `[stake]` `clock_skew_minutes`, `unknown_*`) and given up only after a day with
  the bet lists showing no such bet. Each order always sends the same one-time key. The helper keeps every answer in
  `chrome.storage` until the app has it. The Logs health strip lists unknown orders.
- **R6:** order status changes lock the row or are conditional, so a cancel, an expiry and the helper can't
  overwrite each other. **R7:** switching a strategy off cancels its queued real orders; each order is re-checked
  (strategy on, approval threshold) right before it goes out. A chain keeps its own mode when the strategy moves
  between Approve and Auto, or from Paper to real money (owner's rule of 2026-12-05). **Paper stops real money**
  (owner's call 2026-12-11): putting a strategy in Paper cancels its queued real orders like switching off does,
  rejects any still queued at send time, and a real slip's winnings wait instead of rolling on; they roll on, still
  real, if the strategy goes back to Approve or Auto.
- **R8:** helper **v0.1.9** really updates itself. **Owner, once:** reload the extension in `chrome://extensions`
  (v0.1.8 can't do it by itself); later versions load on their own.
- Tests: `tests/test_review_phase2a.py`.

**The dashboard redesign is in `main` (PR #79, 2026-12-08).** The 2026-12-06 impeccable redesign had sat
uncommitted in the owner's main checkout, which made `start.ps1` refuse every auto-update ("files changed by hand
here"). It is now committed (with `DESIGN.md`, `PRODUCT.md`, `.impeccable/` and the design skill in
`.claude/skills/impeccable/`), and the main checkout is clean again apart from the two review docs. **Previewing a
branch:** `.claude/launch.json` starts a read-only API (`SA_BACKGROUND=0`, port 8010) and the dashboard on port 5180,
so a preview never runs the loops next to the real app on 8000/5173. A worktree needs the main checkout's `.venv`
(a junction) and a local copy of `.env`; both are git-ignored.

**Phase 8 (done 2026-12-08): the code review's dashboard items** (details in `docs/review-phases.md`).
- **Error boundary:** a page that throws (e.g. a setting key missing after an update) shows "This page couldn't be
  drawn" with the error and a Reload / Try again button; the sidebar and every other page keep working. The crash
  is logged under part **"dashboard"** on the Logs page (`POST /api/logs/dashboard`).
- **Settings page:** sends only the values you changed, so the section's other defaults keep following
  `settings.toml`; an empty or non-numeric number box (or bad JSON) is marked red and blocks Save instead of saving 0.
- **Errors read properly:** a 422 shows its message ("values: Field required"), not "[object Object]".
- **Logs:** "Load older events" freezes the newest page while you look back (no gap); "Back to the newest" resumes.
- **Players** no longer re-asks the API every 15 s. **Value bets:** the slip header says what the strategy really
  does (matches, total odds, likeliest picks, no value rule) and negative values print "−3.0%", not "+-3%".
- **No hard-coded values:** `ui.matches.page_size`, `forward.value_min_edge` (Matches' value flag) and
  `scraper.form_default_days`. **oxlint: 0 warnings** (was 16); new hooks in `frontend/src/lib/hooks.ts`
  (`useResettable`, `useFollowActive`, `useNow`) replace "copy a prop into state and reset it in an effect".
- **Left for the backend phases:** intervals on the Models page (ML 9) need per-match losses stored with each
  backtest (phase 11; `/api/models` has none today); settings checks, ranges and dropping stale overrides (phase 7).

### Health check (2026-12-05): every page, every API route, every error
Done before closing all old Claude sessions so the next one starts clean. **Sessions:** all 14 other sessions had
finished: no open pull requests, no unmerged branches, no uncommitted work in any of the 16 worktrees, no stashes.
**Desktop shortcut:** `SportsAnalyzer.lnk` → `Start SportsAnalyzer.cmd` → `start.ps1` (current; updates itself to the
newest `main` on a fresh start). **Chrome extension:** Chrome loads it unpacked from `SportsAnalyzer\extension`; it was
running v0.1.6 while the folder had v0.1.7, which is why the helper now updates itself (above).

**Dashboard pages (22), each opened in a browser with the app running:** Overview, Live analysis, Bet slips,
Autopilot, Data sources, What API-Football has collected, Matches, Value bets, Models, Forward test, Patterns,
Training, Players, Team news, Settings, Scraper, Stake, Bet ledger, Results, Identity review, Logs, and `/strategies`
(redirects to Overview). **All load, with no browser console errors and no failed API calls.** What they show that
looks like an error is history, not a fault: three old Stake orders marked Failed (#5 on 25 Nov "outcome
unavailable"; #7 and #8 on 2 Dec, fixed since), training runs #7 and #8 failed on 4 Dec (fixed: settings re-read
safely, self-healing), and scraper run #164 (espn_matches) failed because the app was stopped while it ran.

**API (93 routes: 61 GET, 28 POST, 4 PATCH):** every GET route was called once against the running app; all answer
200, except two that answer as designed: `/api/matches` without `league` and `season` (422: both are required) and
`/api/stake/helper/token` without the `X-Requested-By: sportsanalyzer` header (403). POST/PATCH routes change things
(bets, switches, runs), so they were not called; the test suite (855 tests) covers them.

**Open problems found (most important first):**
1. **Bet slips is slow, and slows everything while it runs:** `GET /api/slips` takes 11–13 s on every call (it runs
   the full plan, with a trace, for all 11 strategies, each checking 5 models). Part of that work runs on the API's
   event loop, so other requests made at the same time wait 3–5 s (seen on Overview and the API-Football page).
   Fix: share the per-model predictions and the pick correction across strategies within one request, and run the
   heavy part in a worker thread.
2. **Pattern run #4 failed** (05:56 UTC, after training run #10): `TypeError: Invalid value '[…]' for dtype
   'float32'` (pandas, an array assigned where one number was expected). Run #5 on the next training run worked, so
   it doesn't happen every time; no traceback was kept (it predates the log system). The next failure will have a full
   traceback on the Logs page.
3. **ClubElo still fails** (connection refused, also from outside: their service is down). Nothing to fix on our side;
   the collector keeps retrying.
4. **The Odds API** spends its daily share of the 500 free monthly credits early; the rest of the queue waits for the
   next day (by design: `daily_budget`).
5. **API stopped answering 40 s after start-up** (18:09, a client dropped mid-accept, WinError 64) and **the dashboard
   server died** at the same time: fixed the same day (API keeps listening; both restart themselves; see above).
6. `tests/test_eventlog.py` timing tests failed once each under full-suite load, and pass on their own (flaky, not
   broken).

### Known issues / gaps
- **Moved kick-offs** (2026-12-04): the fixture sources we read days ahead keep old times when a league moves a match, and the real-money check then refused Stake's price ("Stake's kick-off time differs from ours"; 35 upcoming matches were stale). `af_details.apply_kickoffs` now takes the time from API-Football's hourly current fixture lists in every results cycle. After Pro ends (2027-01-04) the free plan has no current season, so a match no fresh API-Football list covers takes ESPN's schedule instead (built; checked 2026-12-13, see "Ready for the end of API-Football Pro"). Since 2026-12-09 only lists younger than `kickoff_list_max_age_hours` (48) move a kick-off (code review D2), so the last Pro list can't set moved matches back to a stale time.
- Models are honest and calibrated but **weaker than the market**; the player layer and injuries are the plan to close the gap. Don't enable auto mode for real money until paper trading shows a calibrated, positive edge.
- Pinnacle closing odds stop partway through 2025/26; market-average closing odds are the comparison from then on.
- API-Football is on the **Pro plan until 2027-01-04** (7,500 requests/day). Nothing needs changing by hand when it ends (2026-12-09): the collector reads the plan from `/status`; once it isn't in `paid_plans` (or, before any answer, after `pro_ends`) the budget drops to `budget_after_pro` (90), the back-fill reserve to a share of it (D9), and the pace follows the plan's per-minute header. The free plan has no current season, so the `current_*` kinds come back "unavailable" and are tried again weekly. Everything already collected stays in the raw store and the `af_*` tables.
- ESPN's robots.txt returns 403 to automated tools (Scrapy treats that as "no rules"). Requests stay polite: one per 2 s, cached.
- Stake GraphQL requests carry no `operationName`; names are parsed from the query text. The learned bet mutation is `BetSlipFooter_SportBet`.
- 35 ESPN teams (mostly Spain) stay unmatched until the backfill provides evidence; they show on Identity review.
- **Learned Stake requests** (from the owner's tab, Learn mode): single bet `BetSlipFooter_SportBet`; multi `BetSlipFooter_SportBet#multi` (same mutation, several `outcomeIds`, empty `identifier` kept); own open bets `FetchActiveSportBets` (`user.activeSportBets[]` with `potentialMultiplier`, `cashoutMultiplier`, `cashoutDisabled`; re-run by the helper every minute with limit 50); cash-out `SportBetPreview_CashoutSportBet(betId, multiplier, cashoutPercent)`. **Cash-out values are computed by Stake in the browser** from streamed odds (no server endpoint; `cashoutMultiplier` in the bet list is a ceiling, not the live value). The dashboard shows availability exactly (all unsettled legs' markets active) and an *estimate* (`cashout_view`, ≈ potential ÷ Π current odds × 0.9617 per leg, calibrated on the owner's screen). **Dashboard cash-outs never send a computed multiplier**: on the owner's click the helper (extension v0.1.3) opens the bet's page in the owner's Stake tab (`?iid=sport:…&modal=bet`), presses **Stake's own Cashout button** (and Stake's confirm button if shown), and reports Stake's `cashoutSportBet` answer with the exact payout. If the button is missing or disabled it stops and reports why. This depends on Stake's page layout; if Stake redesigns it, update `runCashout` in `extension/content.js`. **Never use `BetsBoard_HighrollerSportBetsBase`**: it is the public board of *other people's* bets. `parse_sport_bets` only accepts bets under `user { }`.
- Multi legs are treated as independent (legs always come from different matches).
- **Fixed 2026-11-25 (night):** the learned "place bet" request had been picked up as the cash-out mutation (its name contains "Bet"); `is_bet_mutation` now excludes cash-out requests, so real bets use `BetSlipFooter_SportBet`. Bets that leave Stake's active list (settled or cashed out) are now marked `closed` on the next helper refresh, but only when the response really is the owner's `user.activeSportBets` list and holds fewer than 50 bets. Whether a real bet and each of its legs won or lost is now read from Stake's Settled list (2026-12-03, see below).
- **Owner's instruction (2026-11-25): cash-out is parked.** Don't work on it further unless asked. The main page no longer shows cash-out figures.

### ML models (built 2026-11-26)
- **Features** (`backend/models/features.py`, all point-in-time, tested): Elo; form over the last 5/10 matches (goals,
  shots, shots on target, corners, points) and exponentially weighted; venue form; rest days; matches played;
  **opponent-adjusted attack/defence ratings** on goals and on shots on target (online, carried across divisions so
  promoted/relegated teams stay on one scale); finishing rate; head-to-head; league, tier, month, season progress.
  No odds: `assert_features_odds_free`, and `tests/test_odds_firewall.py` scans the code.
- **Families** (`backend/models/ml.py`): since 2026-12-25 a regression (`backend/models/regression.py`, one model for all
  leagues, see "A better model" near the top), XGBoost (5 boosters: 1X2, O/U 2.5, BTTS, home goals, away goals; CUDA) and a
  residual MLP with a head per market (Poisson goal rates; CUDA).
- **Per league:** each family trains a *global* model on all leagues, then fine-tunes a copy per league (XGBoost: extra
  trees at a lower learning rate; NN: extra epochs at a lower learning rate). **Auto** picks global or league per league
  using only earlier seasons' results. **ml_ensemble** averages the global XGBoost and NN models (since model review phase 12; a model adding under 0.001 is left out).
- **Validation:** walk-forward by season from 2018/19 (each season predicted by models trained on earlier seasons; early
  stopping on the latest 15% of the training data). Results go into `model_runs` like Elo/Dixon-Coles, so the Models
  page compares everything and strategies can select `xgb`, `xgb_league`, `xgb_auto`, `nn`, `nn_league`, `nn_auto`,
  `ml_ensemble`.
- **Live:** final models are saved in `data/models/` (git-ignored); the automation loop re-predicts upcoming matches with
  them every 6 h. Train from the **Training** page (or `python -m backend.training --models xgb,nn`).
- **GPU setup:** `pip install xgboost` and
  `pip install torch==2.15.0+cu132 --index-url https://download.pytorch.org/whl/cu132`
  (plain `pip install torch` gives a CPU-only build on Windows).
- **First results (run #1, 2026-11-26, 5.5 min on the RTX 4050; 31,884 matches 2018/19 to now, 1X2 log loss, lower is
  better):** ml_ensemble **1.0221**, XGBoost global 1.0223 (auto 1.0226, per-league 1.0228), neural net 1.0259, the old
  blend 1.0244, bookmakers' closing prices 1.0062. XGBoost/ensemble are now the best models on 1X2, O/U 2.5 and BTTS,
  **but still behind the market, so not bettable yet.** Per-league fine-tuning helps in a few leagues (XGBoost: Ligue 2;
  NN: Championship, La Liga, Segunda, Bundesliga, 2. Bundesliga, Serie A) and "auto" uses it only there. The missing
  edge has to come from information the market has and we don't yet: lineups, injuries, player quality.

### Free-plan API collector (built 2026-11-26)
Data sources page: master switch, one switch per provider, daily budget box, today's usage meter, queue progress and
recent requests. Off by default. Runs inside the API server (`backend/collector/engine.py`): one request at a time per
provider, spaced below each plan's per-minute limit, stopping at the daily budget (per UTC day, table `provider_usage`).
Every response is stored untouched in `raw_provider_observations` first. Odds endpoints are refused in code.

| Provider | Free plan | Collects | Status |
|---|---|---|---|
| API-Football | **Pro until 2027-01-04**: 7,500/day, 300/min, every season | fixture lists and injury lists 2015/16 to now, coach histories, then **match details in batches of 20** (team stats + xG, player ratings/stats, lineups); current season fixtures hourly, injuries every 6 h | **on**, budget 7,300/day (since 2026-12-04; was 90/day on the free plan). See "API-Football Pro" below |
| football-data.org | 10/min, 12 competitions incl. Champions League | squads (Players page), match lists 2024/25 to now for the 6 top divisions + CL; current season re-fetched every 6 h | **on since 2026-11-26** (key in `.env` as `FOOTBALL_DATA_API_KEY`; budget 450/day, 10/min). Since 2026-12-04 its match lists are used (final scores, "European games" inputs); see "Live analysis" below. Euros 2026/27 returns 404 (no tournament), marked unavailable |
| OpenLigaDB | free, no key | Bundesliga + 2. Bundesliga 2015 to now with goal minutes | on |
| TheSportsDB | test key, ~30/min | team metadata | on |

Parsing: API-Football fixture lists are parsed straight away (teams and fixtures registered, per-fixture follow-ups
queued). Other responses wait in the raw store; their parsers (player stats → `match_players`, injuries → availability
features, OpenLigaDB goal minutes, football-data.org CL matches) are part of the player-layer step below.

### Player layer (started 2026-11-26)
- `backend/models/players.py`: per-player **with/without impact** = team goal difference per 90 with the player on the
  pitch minus off it, shrunk to 0 until ~8 matches of minutes each way, older matches fading (half-life 1 year).
  Point-in-time lineup features for every match: starting-XI impact, starters' recent minutes, number of regulars (11
  most-used in the last 6 matches) not starting, and their impact. Upcoming matches use the expected XI (the regulars).
  Own goals are credited from the final score. Tested in `tests/test_players.py`.
- These 8 features are part of `FEATURE_COLUMNS`, so every training run uses them (NaN where no lineups yet).
- **Players page**: players by impact (filter by league, search), team squads and a **best XI** (4-3-3, 270+ minutes).
  API: `/api/players`, `/api/players/teams`, `/api/players/teams/{id}`.
- Fixed 2026-11-26: the ESPN loader crashed when a player appears twice in one match (it stopped every load at that
  match, leaving ~4,000 scraped matches unloaded); it now keeps the entry with the most minutes.
- **Lineups load every 15 minutes while a crawl runs** (they used to load only when a crawl finished, which for a
  multi-hour backfill meant nothing for hours). A Postgres advisory lock keeps two loaders from colliding. On
  2026-11-26 this linked all 10 leagues (67 matches left waiting, down from ~2,000); 7,270 matches have lineups.
- Squads/best XI only count **current** players: played for that club within ~5 months of its latest match we hold
  (so De Bruyne leaves Man City's squad; he reappears at Napoli once Serie A lineups load).
- **First test (run #3, England only had lineups, ~16% of matches): player features did NOT help** (Premier League
  XGBoost 0.9810 → 0.9825; NN worse). So player and news features are **switches per training run** (Training page,
  "Extra inputs"; off = blanked, as if never seen; saved with each model so live predictions match). Live models were
  retrained with both off (run #4). Re-test with players on once all 10 leagues have lineups.
- Still to do: transfer what-ifs, player vs opponent style, 3D style maps, injuries (API-Football collector feeds them).

### News and team form (built 2026-11-26)
- **Scrapy spider `espn_news`** (`backend/scraping/spiders/espn_news.py`): ESPN's public news JSON, 1 request per league,
  **every hour** automatically (runs alongside the match scraper). Articles carry ESPN team/player IDs, so they link to
  our teams through the existing ESPN mappings (`backend/scraping/news_loader.py` → `news_articles`, `news_mentions`).
- **Reading the articles** (`backend/scraping/news_analysis.py`): transparent football word list; sentiment −1..+1
  (headline counts double; betting talk stripped), injury flag, manager/form/transfer flags. First run: 475 articles,
  768 team links.
- **News features** (7 days before kickoff, strictly before match day): news volume, average sentiment, injury
  stories, per side. Switch "News features" on in a training run once a few weeks of hourly news exist (ESPN's feed
  has no deep archive, so history builds up from now).
- **Team news page**: 7-day team mood (positive/mixed/negative), latest scored headlines with team tags and injury
  badges, filter by league/team/injuries.

### Always on, and waiting out rate limits (2026-11-26)
- **Scraper**: `backend/scraping/auto.py`, called by the automation loop every 15 min (switch on the Scraper page, on by
  default): resumes the 2019→now backfill until it finishes, then every 6 h scrapes the last 10 days and next 14.
- **Rate limits**: `backend/scraping/middleware.py` pauses the whole crawl on HTTP 429/503 (Retry-After, else 1 min
  doubling to 15 min) and retries the same page. The collector pauses a provider until the next UTC day when its quota
  is used and backs off 60 s on 429. Bets are capped separately (.env).

### Plain-English guide on every page (2026-11-26)
`frontend/src/components/Guide.tsx`: on screens 1536 px and wider a side column, otherwise a fold-out box, explaining each
table in plain words with a live Good / Medium / Needs-work verdict (e.g. "Behind market", "Improved", "Still filling").

### More sources: news feeds, xG, team match stats (2026-11-26)
- **RSS news** (`backend/scraping/spiders/rss_news.py`, spider `rss_news`): BBC Sport, The Guardian and Sky Sports football
  feeds, listed in settings (`[[news.rss]]`; add or remove feeds there). Robots.txt allows them. Runs with the ESPN news
  (`news.spiders`). RSS has no team tags, so teams are found **by name** in the headline/summary using every name we know
  (ours + provider labels) plus **nicknames** from settings (`news.team_names.nicknames`: Spurs, Palace, Barca...);
  ambiguous words ("united", "city", "reading"...) are skipped (`news.team_names.ambiguous`). First run: 155 articles,
  169 team links.
- **xG via API-Football**: each finished fixture now queues `fixtures/statistics` (team stats incl. expected goals) before
  `fixtures/players` (`collector.providers.api_football.followups`). Results are saved to `team_match_stats` as `af_*`
  (e.g. `af_expected_goals`). Needs the API-Football collector switched on (free plan: ~90 requests/day).
- **Team-stats feature group** (`team_stats`, Training page switch): recent average of possession, pass accuracy,
  accurate passes, tackles, interceptions, crosses, blocked shots and xG, for and against (list in
  `features.team_stats`). Sources: ESPN match stats (scraper) and API-Football xG.
  **A/B test 2026-11-26** (XGBoost global, walk-forward 2020/21 to now, 24,311 matches): without team stats 1.0214,
  with 1.0220 (England, which has the stats: 1.0259 vs 1.0276). No gain yet, so it stays **off by default**; re-test once
  API-Football xG has been collected (switch the collector on).
- **xG before player stats (fixed 2026-12-03):** until today every API-Football request went to `fixtures/players`
  (310 done, which nothing parses) and **none** to `fixtures/statistics` (0 of 11,580; 0 rows with `af_expected_goals`).
  Cause: 3,478 player-stats tasks queued before xG existed kept their old priority (50, no +10 offset), tied with the
  2024/25 xG tasks (also 50) and won on their lower task id; queued tasks were never re-prioritised (`on conflict do
  nothing`). Now `expand_followups` (every daily plan and after each fixture list) **re-prioritises still-pending
  follow-ups to the current settings** (done tasks untouched), so a changed `priority_offset` applies to the whole queue;
  the first plan after the restart repaired the stuck tasks. Each follow-up in
  `collector.providers.api_football.followups` also has **`hold`**: `fixture_players` is `hold = true` (queued, never
  fetched) until a `fixtures/players` → `match_players` parser exists; set it to `false` to fetch them. The Data sources
  page shows "Player stats: N on hold". Quota use is unchanged (same 90/day budget, odds endpoints still refused).
  Tests: `tests/test_collector.py`.
- **Not used, on purpose:** Understat returns an error page to non-browser clients (that is blocking automated access;
  we don't disguise ourselves as a browser). Sofascore, WhoScored, Transfermarkt, FBref and Flashscore block or forbid
  automated collection. StatsBomb open data is allowed but covers few of our league-seasons; it can be added later.

### Forward test, self-correction, automatic data selection and retraining (2026-11-26)
- **Strategy fields say when a change is saved** (2026-12-11, `NumberField` in
  `frontend/src/components/StrategyControls.tsx`). A field saves on Enter or when you leave it; until then it is
  outlined amber with "Not saved", and Escape undoes. A value outside the field's range, or one the server refuses,
  snaps back to the saved value with the reason under the field, so the field always shows what the next automatic
  cycle (which reads every strategy fresh from the database) will use. Messages wrap inside the field so the other
  fields never move under the mouse.
- **Growth table: one row per slip of a flow** (2026-12-11). The "If every slip of a flow wins" table on each
  strategy card shows as many rows as that strategy's "Slips per flow" (`/api/strategies/growth?steps=`, capped at
  `strategies.flows.max_slips_per_flow`), in a box about eight rows tall that scrolls under a fixed header; its
  simulated runs bank each flow after that many wins. Without a strategy it shows
  `strategies.compound.calculator_steps` rows.
- **Performance report corrects for luck across many groups** (2026-12-11, `backend/evaluation/performance.py`
  `family_z`). Idea taken from the "deflated Sharpe" in an outside maths repo (nothing of it installed or copied): when a
  table checks many rows at once (leagues, edge and price bands, calibration bins, models, strategies), about one in
  twenty looks clearly good or bad by luck at a plain 95% range. Each row's range is now widened for how many rows that
  table has (Bonferroni, from `evaluation.interval_z`, no new setting), so a row is "clear" only if it survives that.
  The headline questions (the strategies' model against the bookmakers, its value bets, CLV) are single questions asked
  in advance and keep the plain range. The page says under each table how much its ranges were widened.
- **Match stats no longer overwritten** (2026-12-10, `backend/scraping/loaders.py`, `backend/collector/stats_repair.py`).
  `team_match_stats` holds ESPN's stats, API-Football's `af_` and Bzzoiro's `bz_` in one row per club per match. The
  ESPN scraper replaced the whole row whenever it read a match again, erasing the others. Found when the owner
  questioned the Live analysis reasons for Magdeburg v Nürnberg: the weekend of 4–7 December had almost no
  API-Football stats (97 matches of 2026/27, about 540 older), so the live `af_stats` inputs were missing every team's
  latest game. The scraper now merges like the others. The lost stats were rebuilt from the stored answers (184
  answers re-applied), and the automation loop re-runs that repair every `collector.stats_repair_every_hours` (24),
  touching only matches whose row has none of a provider's stats. Tests: `tests/test_stats_repair.py`. Every other
  number in that panel checked out against the raw matches (Elo, expected shots on target, home goals in the last 5, form).
- **Live analysis "Strongest reasons" in fixture order** (2026-12-10): home on the left, away on the right (it was
  the other way round, so the reasons read as backwards from the fixture). The panel now counts how many reasons favour each
  side and says they are XGBoost's, against an average match that already includes home advantage. Checked on 60
  upcoming matches: 213 reasons leaned home and 207 away, matching the predictions (correlation 0.97).
- **Performance report** (2026-12-10, Analysis → Performance report, `backend/evaluation/performance.py`,
  `[performance]`, `docs/how-it-works.md` §5.1): one page that says whether anything is working, on live matches
  only, every figure with a 95% range. The questions: do the models beat the bookmakers' closing prices, do they match
  their back-test, are their chances honest, do the pretend value bets and the strategies' slips make money, what
  the model claimed against what it got, CLV, and how many more matches or bets before an edge could show.
  **First reading (225 settled matches, 2026-11-27 to 12-09):**
  - The ML ensemble was 0.019 log loss per match behind the bookmakers on 1X2, range [−0.038, 0.000], so not yet
    clearly worse. The plain neural nets were clearly worse. Every model's live log loss was in line with its back-test.
  - Value bets returned +6% per unit (range −29% to +42%, 135 bets) where the model claimed +14%, and beat the
    closing price only 37% of the time (CLV −1.1%). About 19,000 bets would be needed to tell a 3% return from zero.
  - Real slips: −₹11.12 on 13 (clearly losing). By the model's own chances the strategies' multis were placed at a
    negative claimed edge (Compounder about −33%, all paper slips about −46%).
- **Mock bets on every upcoming match** (`backend/forward.py`, Forward test page). Inside the app only, never sent to
  Stake. Every automation cycle copies each model's live prediction for each upcoming match into `forward_predictions`
  (it keeps updating until kickoff, then it is **locked**) and records pretend 1-unit bets in `mock_bets`: the
  *favourite* and *value* picks (p × price − 1 ≥ `forward.value_min_edge`, price = Stake's captured price, else the
  pre-match market average; used only as the payout). After the match it is settled: log loss, right/wrong, mock profit.
- **The models learn from their misses:** after settling, each model gets a fitted *temperature* (T > 1 = it was
  over-confident, so probabilities are softened). Once a model has `forward.calibration_min_matches` settled matches,
  the correction is applied to its live predictions automatically. Page shows profit, rolling scores, calibration on real
  future matches, per-league results and each model's correction.
- **Training uses everything, keeps what helps:** with `training.auto_select` (default on) every run first tests each
  extra data group (players, news, team stats, injuries) with a quick backtest on the latest seasons and keeps the
  ones that lower log loss (`training.auto_select_min_gain`). The Training page shows what was kept and why.
  Since 2026-12-10 it tests with the live ensemble's model (now the neural net), and after the one-at-a-time test it
  runs forward selection. Groups that each help too little alone are kept when a run of them, added one at a time,
  clears the bar together (`auto_select_stepwise`, `auto_select_max_added`). Recent matches can count more
  (`recency_half_life_days` per model, off by default), and automatic tuning decides whether to use it.
- **Model settings tune themselves** (2026-12-09, `backend/models/tuning.py`, `[tuning]`): XGBoost's and the neural
  net's settings used to be set by hand. A training run now searches them when due: every 28 days, when the chosen
  input groups changed, or when "Tune the model settings" is ticked. The search scores up to 60 tries for each model (about
  10 s each) on two seasons before the held-out three, then checks the 3 best on the next season over 2 seeds.
  It adopts the winner only if it beats the settings in use there by 0.0003 log loss, with an interval above zero.
  Adopted values go to `data/tuned_settings.json`, under your Settings-page changes, which always win and are never
  tuned. The Training page shows the settings in use (default, tuned or yours) and each run's tries. Details:
  docs/how-it-works.md §4.2.
- **First tuning, run #15 (2026-12-10): nothing adopted.** 60 tries per model on 2021–2022. The best tries
  looked about 0.001 better there, but on the check season (2023) the gains shrank: XGBoost +0.0005, interval
  −0.0003 to +0.0013; neural net +0.0004, interval −0.0005 to +0.0013. Neither is clear of chance, so the
  hand-set settings stay. XGBoost's best tries all had shallow trees (depth 2) with heavy regularisation, a hint
  that the inputs carry little signal the trees can still use. The model settings are not what keeps the models
  behind the bookmakers. Run #15's back-test (32,120 matches, squad strength in, af_players out): XGBoost 1.0219
  and neural net 1.0209 on 1X2, the same as run #12 within chance.
- **Injuries:** API-Football injury lists → players ruled out / doubtful per team per match (`injuries` group).
- **Retrains itself** every `training.retrain_every_days` (7) from the automation loop.
- **News sentiment** = weighted mix (`news.sentiment_weights`) of the football word list and **VADER** (open-source
  general sentiment model, `vaderSentiment`). Both scores are kept on each article (`signals.words_score/vader_score`).
- **Start at log-on: REMOVED by the owner on 2026-12-05** (task "SportsAnalyzer" unregistered with `scripts\install-autostart.ps1 -Remove`; start the app with `.\start.ps1`; re-install only if the owner asks). History: (installed 2026-11-26, task "SportsAnalyzer", 60 s delay; since 2026-11-29 it runs `start.ps1 -Unattended`: waits up to 10 min for Docker, retries 3 times, logs to `data/logs/autostart.log`, never waits for Enter. The first version failed on 2026-11-29 because Docker Desktop was still starting):** `powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1` creates a
  Windows log-on task that runs Start SportsAnalyzer.cmd (`-Remove` deletes it). With it, the app runs with no one
  touching it: scraping, collectors, news, predictions, mock bets, learning and retraining all happen on their own.
  **The task runs Windows PowerShell 5.1, not PowerShell 7.** In 5.1, with `$ErrorActionPreference = 'Stop'`, a
  program whose error output is redirected (`docker info *> $null` while Docker Desktop starts) stops the whole
  script. That made every log-on fail from 2026-11-30 to 2026-12-02. So `start.ps1` runs programs through two helpers
  that only look at the exit code: `Quiet` (silent, through `cmd /c`, used for `docker info` and `taskkill`) and
  `Run` (shows output, used for `docker compose`, `alembic` and `npm ci`). Any other unexpected error goes through
  `Fail`, so it is logged and retried. **Test changes to `start.ps1` with
  `powershell.exe -NoProfile -ExecutionPolicy Bypass -File start.ps1 -Unattended`, not with pwsh.** On 2026-12-02 this
  was tested under 5.1 with a stand-in `docker` that failed like a starting Docker Desktop for its first 5 calls. The
  old script died at once and the fixed one waited, then brought everything up. A real cold start (Docker Desktop
  quit first) wasn't run because a 2-year ESPN backfill was scraping. The next log-on is that test: check
  `data/logs/autostart.log`.

- **Training run #5 (2026-11-26, first with auto data selection, 44,091 matches, 39,860 training rows, 132 features).**
  Selection test on 2024/25 onwards (baseline log loss 1.01772): **news kept** (−0.00048), players dropped (+0.00022),
  injuries dropped (+0.00021, only 2022–24 coverage), team stats dropped (+0.0031). Backtest from 2018/19:
  XGB global 1.0222 / league 1.0229 / auto 1.0224; NN global 1.0239 / league 1.0228 / auto 1.0232;
  **ML ensemble 1.0208** (run #4: 1.0218; market 1.0062), accuracy 48.6%. Run #5's models are now live.

### Multi bets with target odds, and the match analysis window (2026-11-29)
- **Bet type per strategy** (Overview → Strategies): *Individual bets* or *Multi bet*. Stake sizing is separate
  (`kind` = % of pot or Kelly) and applies to both, so compounding (`reinvest_pct`) works the same for multis: the
  slip's stake is a share of the pot, which grows with reinvested winnings while the target odds stay fixed.
  Migration `e5a9c3d7f1b2` adds `strategies.bet_style` / `target_odds` and turns old `kind="multi"` rows into
  `kind="flat", bet_style="multi"`.
- **Target odds** (e.g. 5): `build_target_multi` in `backend/strategies/core.py` looks at every priced selection on
  every analysed upcoming match (one leg per match), and for each leg count and total-odds level keeps the most
  likely combination (dynamic programming on log odds, resolution `strategies.multi.price_step`). From the slips
  within ±`strategies.multi.target_tolerance` of the target it picks the highest expected value (chance × odds);
  the slip must beat the strategy's `min_edge`, each leg must be fair value or better (`min_leg_edge`).
  Unit-tested against brute force (`tests/test_target_multi.py`). No target = old fixed-leg multi.
- **Preview bets** button on each strategy: what it would bet right now (nothing placed), with matches analysed,
  priced, picks that passed, the slip's total odds, chance, value, stake and returns (`POST /api/strategies/{id}/preview`).
- **Match analysis window** (click any match on the Matches page or any leg in a preview;
  `GET /api/matches/{id}/analysis`, `frontend/src/components/MatchAnalysis.tsx`): every model's 1X2/goals view,
  prices and edge per market, side-by-side team comparison of the model inputs (strength, form, venue form,
  players, news, schedule, team stats; which side each favours, tally), recent form, previous meetings, most
  influential players and latest news with mood. Metrics, labels and "higher/lower is better" come from
  `[analysis]` in settings. The inputs are saved for upcoming matches at each ML prediction refresh
  (`analysis.live_features_file`); finished matches show everything except the comparison.
- New starter strategy "5x multi, compounding" (off, paper mode).
- Limitation: a leg needs a price. Real-money modes use Stake prices only (captured by the helper for linked
  fixtures); paper mode can also use the market average, which many upcoming matches don't have yet.

### Site fixes, Value bets page, recent results, Stake price refresh (2026-11-29)
- **Team news mood by league** now uses the league each team plays in (its latest match), not the feed an
  article came from (a 2. Bundesliga story mentioning Chelsea no longer puts Chelsea in 2. Bundesliga).
- **Value bets page** (`/value`, `backend/api/routes_value.py`): every priced selection on every upcoming match,
  ranked by edge, filters for model / league / market / price source / minimum edge; click a row for the match
  analysis. Shows the price's implied chance next to the model's, with a warning that our models are still behind
  the market, so very large edges are more often model error.
- **Recent results first:** the scraper now runs a small "recent results + upcoming fixtures" crawl every
  `scraper.recent_every_hours` (2) *alongside* the history backfill. Before, recent results waited for the whole
  backfill, which restarted whenever the app restarted, so finished matches weren't loaded and nothing settled
  (strategy bets, forward test).
- **Stake page** hides prices for matches that have kicked off.
- **Automatic Stake price refresh** (helper v0.1.4): every `stake.price_refresh_minutes` the app hands the helper
  Stake's own `TournamentIndex` request (learned in Learn mode) for each league (`stake_slug` per league in
  settings, slugs taken from Stake's responses) and market group (`stake.price_refresh_groups`, "winner" = 1X2).
  The helper sends them from the logged-in Stake tab and posts the answers to `POST /api/stake/helper/prices`
  (parsed, stored, linked to our matches). Read-only: it never bets. **Reload the extension** in
  `chrome://extensions` after pulling (version 0.1.4), and keep a Stake tab open.

### Final scores within hours: ESPN, Stake and football-data.co.uk (2026-11-29, later)
- **Problem found:** nothing had settled since the season's recent matches (0 of 312 forward-test matches, no strategy
  bets), because final scores only came from football-data.co.uk's results file, and that file was only imported
  by hand. ESPN already had the scores (the recent-results crawl), but the loader only used ESPN for lineups.
- **`backend/results.py`**, run at the start of every automation cycle (before settling):
  - **ESPN:** completed fixtures of the last `results.days_back` days -> linked matches (status in
    `results.espn_final_statuses`). First test: 74 matches settled; on 98 matches that already had a score,
    ESPN agreed with football-data.co.uk every time.
  - **Stake** (owner's idea): every `results.stake_every_minutes` the heartbeat hands the helper Stake's own
    fixture-page request (`FixturePage_SlugFixture`, learned in Learn mode) for up to `results.stake_batch` linked
    fixtures that kicked off more than `results.stake_after_minutes` ago and still have no score. The helper
    (**extension v0.1.5**) sends it from the logged-in Stake tab and posts the answer to `POST /api/stake/helper/results`.
    Stake's `eventStatus` gives `matchStatus`, `homeScore`, `awayScore`. Final = status in
    `results.stake_final_match_statuses` / `stake_final_fixture_statuses`. The status words Stake actually
    sends are counted in app setting `results` (`stake_statuses_seen`): check them once and adjust the settings if
    needed. Read-only; it never bets.
  - **football-data.co.uk:** the current season's file is re-imported every `results.fdcuk_every_hours` (unchanged
    files are skipped). It overwrites the row with the full record (shots, corners, closing odds), so it stays the
    reference for training.
  - The first source to report a score sets it (`matches.stats.result_source` = espn/stake); later ones are only
    compared, and disagreements are logged and counted, never overwritten silently. A match whose kickoff is in the
    future is never marked finished.
- `GET /api/results/status` (scores per source over the last 2 weeks, matches still waiting); **Results** line on the
  Overview System card. Tests: `tests/test_results.py`.

### Autopilot page: see what the automatic betting does (2026-11-29)
- The owner couldn't see where the analysis happens or what bets are made. **Autopilot** (`/autopilot`, second item
  in the sidebar) shows, for the latest cycle and the last day of cycles (`autopilot.history_cycles`): per strategy,
  how many upcoming matches were analysed, how many have prices, how many picks passed its filters, the slip it chose
  (legs with team names, kickoff, price, model chance, value, stake, returns) and, in one plain sentence, why it bet
  or didn't (switched off, daily limit, no slip near the target odds, blocked by a limit...). Below that: every real
  Stake order with its status (waiting for approval -> queued for the helper -> sent -> placed / failed) and the
  bet's result, and a **Run cycle now** button.
- Backend: `backend/autopilot.py` (`record` after every `run_cycle`, `view` for `GET /api/strategies/autopilot`);
  `run_cycle` now holds `CYCLE_LOCK`, so the button and the 15-minute loop never run at the same time (no double bets).
  Tests: `tests/test_autopilot.py`.

### Strategy set, compounding ladder, growth calculator, wallet strip (2026-11-29)
- **Owner's set:** four value strategies plus **one** Compounder, each able to bet singles or one multi slip:
  *Value singles* (2% of pot, 5% value), *Kelly value* (quarter Kelly, 7%), *Underdog value* (20-50% chances, 8%),
  *Favourites* (55-85% chances, 3%) and *Compounder*. Defined in `[[strategies.starters]]`; migration
  `a7c3e9f1b4d6` renamed the old rows and **archived** the experiments (Treble, the 5x multi variants, the paper
  twin): `strategies.archived` hides a strategy and stops it betting, its bets stay in the ledger. Archive any
  strategy from its Settings.
- **Compounding ladder** (stake size "Ladder", `kind = "compound"`, `starting_bet`): first bet = starting bet;
  after a win the next stake = last stake + reinvest % of that win's profit (rest banked); after a loss back to the
  starting bet; one bet at a time (waits for each result). `ladder_next_stake` in `backend/strategies/core.py`.
- **Real-money stakes are also capped at the Stake wallet balance** (`stake_wallet` in the engine); stakes trimmed by
  the .env per-bet limit are explained in the cycle's notes (Autopilot page).
- **Growth calculator** (Overview -> any strategy -> Growth; `GET /api/strategies/growth`): starting bet, odds,
  reinvest %, chance per bet (default = price + `strategies.compound.default_value`) and starting money (default =
  Stake wallet) -> step-by-step table if every bet wins (stake, returns, banked, money if you stop there, chance of
  getting there) and `simulate_runs` simulated runs of `simulate_bets` bets (median, 10th/90th percentile, chance to
  end up, chance to run out). Amber stakes are above STAKE_MAX_BET (only when one is set). "Use these for the Compounder" saves them.
  It disappeared in the 2026-12-04 "strategies made easy" rework; **back on every strategy card on 2026-12-09** (owner's
  request), restyled in the Evening Ledger design: per slip (stake, odds, reinvest %), the simulation in one joined
  strip, "Use these for <strategy>" saves stake per slip, total odds and reinvest %. Its odds are the strategy's total
  odds at max, so real slips can pay less (`GrowthCalculator.tsx`, `StrategyControls.tsx`).
- **Wallet strip** above the strategies: Stake wallet, money in open Stake bets (and payout if all win), vault,
  per-bet limit and today's count, test budget left.

### Helper v0.1.6: survives app restarts (2026-11-29)
- After every app restart the helper froze until the Stake tab was reloaded: a request cut off by the restart hung
  forever and the helper waited on it. Now every request has a time limit (30 s to Stake / the background, 20 s to the
  app) and a watchdog abandons a tick stuck for 3 minutes. Reload the extension once in `chrome://extensions`.

### Players page: per-club, per-season stats and reliable current clubs (2026-11-29)
- **Bug:** minutes, goals and assists were lifetime totals (every club, every season since 2019) credited to the
  player's latest club (Darnell Furlong: 23,937 minutes "at Ipswich"). Now `backend/models/player_stats.py` counts
  them **per (player, club, season)** from league lineups (full match = 90 minutes, stoppage time not added; unused
  substitutes count as "in the squad" but add no appearance). The page has a **Season** filter (default: latest;
  "All seasons" adds each club's seasons up) and a **Club** filter; a player who moved shows one line per club.
  Impact and on/off GD stay all-seasons (recent matches weigh more), as before.
- **Current club** = club of the latest appearance, cross-checked with **football-data.org squad lists** (already
  collected by the API collector; `backend/collector/squads.py` maps their clubs to ours by name within each league).
  A squad list newer than the last appearance wins (summer signings who haven't played yet, e.g. Ramsdale ->
  Southampton). Where a club has a squad list, a player missing from it who hasn't been named this season is no
  longer "current" (summer departures). The collector now re-fetches squad lists weekly
  (`collector.providers.football_data_org.refresh_days`). Each row shows "current · confirmed" (lineup and squad list
  agree), "now X" (moved) or "left / unknown". football-data.org covers the five top divisions plus the Championship,
  not the other four second tiers, which use the lineup rule alone (`players.current_days`).
- Emiliano Martínez at **Chelsea is correct**: he joined from Aston Villa in August 2026 (ESPN lineups,
  football-data.org's squad list and Wikipedia agree).
- **Checked against Wikipedia (2026-11-29):** Martínez (Villa 2025/26 32 apps/0; Chelsea 2026/27 8/0), Furlong (Ipswich
  40/1 + West Brom 3/0), Calvert-Lewin (Leeds 35/14), Haaland (35/27; 11/9), Ramsdale (Newcastle 12/0), Ferguson (Roma
  16/3) all match. Small gaps: Calvert-Lewin 2026/27 goals 5 here vs 6 on Wikipedia; Kane 2025/26 30 apps here vs 31
  (ESPN lineups). Known limit: loans to leagues we don't cover (Vermeeren, Leipzig -> Antwerp) still show the parent
  club, because football-data.org lists him there too.
- **Identity fix:** ESPN's "Deportivo" (La Coruña, promoted to La Liga) had been manually matched to the defunct
  "Reus Deportiu" on 2026-11-29, so La Coruña's 13 La Liga matches had no lineups and 3 phantom Reus fixtures existed.
  Re-pointed to La Coruna (team 66), phantom fixtures deleted, lineups loaded. On Identity review, check the
  suggested club's recent matches before confirming.
- Tests: `tests/test_player_stats.py`. The saved table (`players.table_file`) is rebuilt automatically when its
  columns change.

### Team news: 41 sources in five languages (2026-11-29)
- ESPN was most of the news. Now **ESPN + 40 RSS feeds** (`[[news.rss]]`, each with `label`, `language`, `country`
  and `league` for single-league feeds): BBC, Guardian, Sky (general + Premier League/Championship, Guardian also La
  Liga/Serie A/Bundesliga/Ligue 1), Mirror, Daily Mail, Football Italia; **Spain** El Mundo (Primera, Segunda), Mundo
  Deportivo (+ LaLiga), La Vanguardia, ABC; **Italy** Gazzetta, Corriere dello Sport, Tuttosport (Serie A and B),
  TuttoMercatoWeb; **Germany** kicker and Sportschau (Bundesliga, 2. Bundesliga); **France** L'Équipe (Ligue 1, 2),
  RMC Sport, Le Figaro, Foot Mercato. Every league has at least one dedicated feed. Robots.txt checked for each
  (Scrapy obeys it on every run). First run: ~1,800 articles, ~40% linked to a team; ESPN fell to under 10% of the
  week's articles.
- **Not used:** club official sites (none of the tracked clubs has a working feed), Transfermarkt (forbids automated
  collection), feeds.as.com (robots.txt refuses), AS and Marca's own feeds (stopped updating; AS's 2022 articles were
  deleted so they don't leak into 2022 training features), The Telegraph (402 to automated readers).
  API-Football injuries stay a model input only: the free plan has no current season.
- **Foreign-language scoring:** `[news.languages.es|it|de|fr]` word lists (positive, negative, injury, manager,
  form, transfer, betting). VADER only runs for `news.vader_languages` (English). HTML and entities are stripped from
  summaries; ISO dates are accepted.
- **Page:** a Sources strip with each source's article count over the last 7 days (click to filter, hover for totals
  and how many were linked to a team), the source on every article, and "N sources" per team.
  API: `GET /api/news/sources`, `GET /api/news/articles?source=`. Tests: `tests/test_news_sources.py`.
- **One story, one article:** an outlet's general and league feeds often carry the same story (~7% of articles).
  The loader stores it once, under the feed that brought it first (same link, ignoring the fragment and tracking
  parameters in `news.tracking_params`), so team mood doesn't count it twice. 102 existing duplicates were removed.

### News in every match analysis; fan sites and blogs; less single-source bias (2026-12-02)
Owner's instructions: the news must be used when each match is analysed, for both teams; and use many kinds of
source (news channels, fan pages, blogs), because relying on ESPN alone biases it.
- **Sources (81):** ESPN + 40 outlet feeds (since 2026-11-29) + **23 club fan sites/blogs** (SB Nation: Arsenal,
  Chelsea, Liverpool, Man United, Spurs, Everton, Newcastle, Barça, Real Madrid, Atlético, Bayern, Dortmund, Juventus,
  Roma; Arseblog, This Is Anfield, Spurs Web, SempreMilan, MilanNews, FcInterNews, TuttoJuve, AreaNapoli, PSG Talk),
  **6 local papers** (Manchester Evening News, Liverpool Echo, football.london, Birmingham Live, Chronicle Live, Leeds
  Live), **9 blogs** (Football España, CaughtOffside, Football FanCast, Football Insider, Planet Football, Calcio News 24,
  El Gol Digital, But! Football Club, Liga-Zwei.de) and **2 fantasy/team-news sites** (Fantasy Football Scout, SOS
  Fanta). Each feed has `kind` and, for club sites, `team` (its articles are always linked to that club). robots.txt and
  freshness checked for each; the spider now also reads Atom feeds (SB Nation). Dropped: stale feeds (Bitter and Blue,
  7500 to Holte, Footradio), Ouest-France (robots.txt), Le Parisien (serves no items to readers).
- **Less bias** (`backend/scraping/news_mood.py`, used by the Team news page, the analysis and the model features):
  a team's mood is balanced: one source counts at most `news.balance.max_articles_per_source` articles' worth, and
  fan sites/blogs count less (`[news.source_kinds]` mood_weight; they lean towards their club). For injuries and
  returns every kind counts the same (fan sites often report team news first).
- **Players named in the news** (`backend/scraping/news_players.py`, run by the loader for every article;
  `relink_players()` re-runs it on stored articles): squad players of the article's teams found by full name or a
  unique surname (with capitals, accents ignored), and the availability phrase nearest to the name in the same
  sentence: **out / doubt / back**, per language (`[news.availability.<lang>]`, with `ignore` phrases such as
  "injury time", Italian "il ko con..." = a defeat, "suspended prison sentence"). A phrase before a name doesn't cross a
  comma. Stored on `news_mentions.status` (migration `b4d2f6a8c1e9`). First pass: 375 statuses in 3,600 articles.
  It is a transparent word rule, not perfect: the analysis always shows the headline behind each status.
- **Match analysis window** now opens with **"What the news says"** (`GET /api/matches/{id}/news`,
  `backend/match_news.py`, news up to kickoff, so finished matches show what was known before the game): a verdict
  (which side the news favours and why), per team the players reported out / doubtful / back with position, regular
  or not, minutes this season, impact and the headline + source it came from, "missing N · impact lost X", the
  balanced mood with how many articles and sources (by kind), manager talk, latest headlines with their source, and
  **stories about both teams**. Settings: `[analysis]` shared_articles, reported_players, `[analysis.news_verdict]`.
- **Models use it too:** new news-group features `news_out_n` (players reported out, doubtful count
  `news.availability.doubt_weight`) and `news_out_impact` (with/without impact the team loses; players rated below zero
  don't count), point-in-time from reports in the `news.availability.days` before the match day; and for upcoming
  matches the **expected XI leaves out players reported out** (next most-used players come in), so an upcoming match
  looks like a played one. News mood features are now balanced the same way. Both appear in the analysis comparison.
- **Saved models no longer break when features are added:** each model keeps the feature list it was trained on
  (`known_features` in `backend/models/ml.py`); today's live models use 132 of the 136 features and pick up the new
  ones at the next retrain (weekly, automatic; auto-selection keeps the news group only if it lowers log loss, and
  with ~2 weeks of news history it may not yet).
- Tests: `tests/test_news_availability.py`, `tests/test_news_sources.py`.
- **Log-on autostart fixed (2026-12-02, separate PR):** it had failed every day since 2026-11-30 because the task runs
  Windows PowerShell 5.1, where `docker info *> $null` (start.ps1) stops the whole script while Docker Desktop is still
  starting, before it can start Docker and wait, and the retries never ran. See "Start at log-on" above.

### Team scope filter, player-to-club map, Value multi strategy (2026-12-02, later)
- **Team scope filter** (`backend/team_scope.py`, `[teams]` in settings): a club's division = the tracked league it
  plays in this season (the competition with most of its matches in its latest season); clubs that dropped out
  (third tier, folded: e.g. Reus Deportiu) have none. Scopes: **Top divisions** (default, tier 1), **+ second tiers**,
  **every club we hold**. Used by the Players page (rows count in the division the club played in that season;
  club list) and Team news (mood list and articles: only stories about clubs in scope).
- **Player-to-club map** (table `player_teams`, migration `c6e8a1f3b5d7`): one row per player with his current club,
  the club's division, whether he is still there, source (lineups / squad list) and his latest season there. Rewritten
  at every Players table rebuild. News linking (`current_squads`) now reads it, so a summer signing is searched for
  at his new club.
- **Value multi** (owner's request: "pick these value bets in a multi leg"): a new starter strategy (`[[strategies.starters]]`)
  that turns the Value bets page into one slip per cycle: legs = value bets (each **5%+** value on its own, new
  per-strategy `leg_min_edge`, migration `d8f2b4c6e0a1`, "Each leg: min value" on the strategy card), one per match,
  best first, **3 legs**, each with a **40%+** model chance (long shots multiply into lottery tickets), slip value
  15%+, 2% of the pot per slip, max 2 slips a day. The Value bets page shows the slip it would bet now ("As one
  multi"). Created **on, in paper mode**; going real (Approve or Auto) is the owner's switch on Overview, needs the
  Stake helper running and Stake prices for every leg (market-average prices can't be bet).
- Tests: `tests/test_team_scope.py`, `tests/test_value_multi.py`.
- **Fixed 2026-12-02: Stake refused every automatic multi** ("Variable $stakeShieldEnabled got invalid value 1").
  Stake's multi request has a true/false `stakeShieldEnabled` switch; the bet-request builder matched any field name
  containing "stake" as the amount (and Python counts True/False as numbers), so it sent the stake (1) there. Amount
  fields are now matched by whole name only and switches are never replaced (`backend/execution/stake_requests.py`,
  test `test_multi_keeps_stake_shield_switch_off`). The two failed ₹1 orders (#7, #8) placed nothing and their
  strategy bets are voided by the next cycle.
- **Only open markets on the very match we analysed** (owner's request, 2026-12-02; `backend/execution/bettable.py`,
  `[strategies.real]`): a Stake price is used only if the outcome is open on Stake, refreshed in the last
  `price_max_age_minutes` (real money; paper keeps `stake_price_max_age_hours`), the fixture hasn't kicked off, Stake's
  kick-off matches ours (`kickoff_tolerance_minutes`; same day if ours is unknown), same league, Stake's home and away
  teams match ours by name (home to home, so a swapped or wrong link can't bet the wrong side), and both teams play in
  `team_scope` divisions this season in this match's league. Checked when a slip is built (the Autopilot notes say
  how many prices were skipped and why) and **again right before the helper sends a real bet**: a failing order is
  blocked ("Not sent: ...") and its strategy bet voided. First check: 216 Stake prices on 72 matches pass; only
  Montpellier v Nantes is skipped (Stake: Fri 19:00, ours: Sat 13:00). Tests: `tests/test_bettable.py`.

### Every leg's own result, and the models learning from what we bet (2026-12-03)
Owner's request after the first real multi lost: detect every individual match we win and lose, and compute it in
the ML system.
- **Every leg has its own result** (table `bet_legs`, migration `e7a3c5b9d1f4`, `backend/bet_results.py`): one row
  per selection of every strategy bet (paper and real, singles and multis; older bets were backfilled) and of every
  real Stake order placed without a strategy (manual ₹1 test bets, labelled with Stake's own fixture and selection).
  Each row keeps the model, league, market, the model's own chance (`p_model`), the chance the bet used (`p_used`),
  the price, the score, **our result** (from the final score) and **Stake's result** (each leg's status in your
  Stake bet lists), and when it was decided. Stake's result counts when it has one (it is what pays); if ours and
  Stake's disagree the leg is flagged `mismatch` and counted, never hidden. Runs every automation cycle (after
  settling) and from the **Re-check results** button.
- **Real slips settled by Stake:** Stake's slip result and real payout are stored on the strategy bet
  (`stake_result`, `stake_payout`); a real slip is settled as soon as Stake settles it (profit = payout − stake),
  and one we had settled differently is corrected and flagged.
- **Stake's Settled list (fixed a silent bug):** opening My Bets → Settled in Learn mode had replaced the Active
  bets request the helper re-runs every minute, so open real bets (#16, #17) were never stored. The two requests now
  have their own slots (`stake_bet_list_op`, `stake_settled_list_op`; a Settled-looking request found in the Active
  slot is moved, `bet_list_ops` in `routes_stake.py`). The helper reads Active every minute and Settled every
  `stake.settled_list_minutes` (10). Read-only: nothing is placed or cashed out.
- **Results page** (new, Betting → Results; `GET /api/bet-results/summary|legs|calibration`, `POST /refresh`): legs
  won/lost, hit rate against the model's chance and the corrected chance, by model, strategy, market, league, price
  range, chance range and mode, with z (how surprising the gap is) and 1-unit profit; slips and ₹ profit per strategy
  (real and paper); every leg with its result. The Bet ledger and Autopilot show each leg's result (and Stake's).
- **Selected-pick correction** (`backend/evaluation/picks.py`, `[picks]` in settings). The picks we bet on are the
  ones where a model is most above the price, so they collect its biggest over-estimates (winner's curse): the
  forward test's value picks said **34.0%** and won **24.3%** (596 picks); Over/Under value picks said 48%, won 25%.
  A Bayesian logistic map `logit(p') = a + b·logit(p) + league offset`, pooled → per market → per model and market,
  each shrunk towards the level above (and the pooled one towards "no change"), a pick chosen by several models
  counted once, fitted on every settled forward value pick and bet leg (599 picks, 144 distinct at first fit;
  active from `min_picks` = 30). **Cross-validated by match:** log loss 0.556 → 0.537, Brier 0.184 → 0.176, mean
  chance 34.0% → 24.7% against 24.2% won. Pooled map a = −0.54, b = 0.94 (blend ou25: a = −0.71); league offsets
  small (ENG1 +0.08, ITA1 −0.05). **Strategies and the Value bets page now use the corrected chance** (each
  candidate keeps `p_raw`); with today's evidence that cuts candidates sharply (Compounder 58 → 2, Value singles
  45 → 5, Value multi 2 → 0), so real betting mostly pauses until picks prove themselves. Switch:
  `picks.apply_to_strategies`. Odds-free: only the model's chance and the result go in (test
  `test_prices_never_enter_the_fit`); the models, forward test and training data are unchanged.
- **Training uses it:** refitted every forward cycle (since 2026-12-24 also right before strategies bet, see
  above); every training run stores the evidence (legs per result,
  correction score); the retrain now also starts early once `training.retrain_after_new_results` (200) matches have
  finished since the last run (still weekly otherwise).
- Tests: `tests/test_bet_results.py` (Stake words, reconciliation, mismatch, manual orders, summary, Settled-list
  repair, correction fit/shrinkage/CV, odds firewall, strategies betting with the corrected chance, retrain trigger).

### Plain-English pages, ML ensemble bets, honest data checks (2026-12-03, later)
Owner's questions: what the Value multi card means, which model bets, what training uses, what the forward test shows.
- **Strategy card** (Overview): one plain sentence says the whole strategy (what it bets, which model, chance and value
  limits, how the stake moves, real or pretend money and the .env cap); every field has a hover explanation (?);
  "edge" is called "value" everywhere ("Min value (whole slip)", "Each match: min value"); the hidden per-match odds
  limits (Min/Max odds per match) are editable; the duplicate Starting bet is gone; a note says when the .env ₹ limit
  overrides Max stake. **Model picker** per strategy (`model` in `PATCH /api/strategies/{id}`, only models with live
  predictions; new strategies get `strategies.default_model`).
- **Preview bets** shows the time and target it was made for, and hides itself when any setting has changed since
  (the owner saw "8.5–11.5" after changing the target from 10 to 20: an old preview, not a betting bug).
- **"Nothing to bet" reasons:** the real reason comes first ("waiting for bet #16 to finish, last match Sat 06 Dec");
  Stake prices that failed the bettable checks are a side note ("Also: …", `skipped_prices` in the cycle report).
- **Default model is now `ml_ensemble`** (`strategies.default_model`): lowest backtest log loss on 1X2 (1.0208 vs blend
  1.0244), O/U 2.5 and BTTS over 31,884 matches. Matches, Value bets and Forward test show it first; the live
  strategies were switched to it. The Models page marks the model(s) placing bets ("betting", "Bets for: …").
- **Training data check:** "Let the training decide" now first measures what share of the tested matches have each
  group's data and only tests groups above `training.auto_select_min_coverage` (20%). Run #5 had kept news on a
  0.0005 gain when under 1% of 2024/25–2025/26 matches had any news (chance). The Training page shows the share per
  group, and the guide says what the models learn from and that bets are not training rows.
- **Forward test:** a bookmakers row (margin-removed prices, comparison only) on the same settled matches, with each
  model's log loss on exactly those matches ("Same matches"); ROI shows how many bets it rests on and is grey below
  `forward.min_bets_for_roi` (200); the correction reads "too timid / too confident" with what it will do.
- Found in passing (separate session, branch `claude/heuristic-wu-23432e`): API-Football had collected 0 xG
  (`fixture_statistics`) and 310 unparsed player-stat responses; the queue order is being fixed there.
- Tests: `tests/test_explained_pages.py`, `tests/test_autopilot.py`.

### Only very sure above ₹5,000 (owner's rule, 2026-12-04)
- Owner: "once the stake goes above 5k, I want the application to make bets which it's only very very very sure of".
- `[strategies.sure_mode]` in settings (editable on the Settings page): when the **Stake wallet** (the helper's latest
  reading of the available balance) is above `above` (₹5,000), **every strategy, paper and real**, only bets a single or
  a whole multi slip whose chance **after the selected-pick correction** is at least `min_chance` (80%) and whose value
  is at least `min_edge` (3%, the same for every strategy). For a multi the whole slip must reach
  80%, so in practice that means one or two near-certain legs; target-odds slips (e.g. 5x) stop betting. If the
  correction isn't active (too few settled picks, or `picks.apply_to_strategies` off) nothing is bet at all in this
  mode (`require_correction`), because the raw model chances on picked bets are over-confident.
- Code: `sure_rule` / `sure_note` in `backend/strategies/engine.py` (applied in `plan`, so previews, the Autopilot
  notes and real cycles all follow it), `very_sure` in `backend/strategies/core.py`. Overview shows an "Only very
  sure: on/off" line under the wallet strip. Tests: `tests/test_sure_mode.py`.
- On 2026-12-04 the wallet was ₹499, so the rule was not active yet.

### Live analysis page, and football-data.org put to use (2026-12-04)
Owner's request: go through all the ML systems and explain how the data is used; fix football-data.org showing as unused;
a page with a nice animated window of the actual analysis on the matches seen through the Stake helper.

**How the data is used (the whole chain, as of today):**
1. *Results and match stats* (football-data.co.uk seed 2015/16 to now, ESPN scraper, and now football-data.org scores)
   → the matches table → Elo, Dixon-Coles and the point-in-time features (`backend/models/features.py`): form over
   5/10 games, weighted form, home/away form, rest, attack/defence ratings on goals and shots on target, finishing,
   head to head, league/tier/season stage.
2. *Lineups* (ESPN, 27k matches) → player with/without impact → expected-XI features (group `players`).
3. *News* (ESPN + 80 RSS feeds) → mood, volume, injury stories, players reported out (group `news`; the only extra
   group the live models use, chosen by the training's auto-selection).
4. *Team stats and xG* (ESPN, API-Football `fixtures/statistics`) → group `team_stats`; *injury lists*
   (API-Football) → group `injuries`; *European games* (football-data.org, new) → group `europe`.
   Groups that didn't lower log loss in the latest test are blanked for the live models (Training page shows why).
5. Models: Elo, Dixon-Coles, blend, XGBoost (global / per league / auto), neural net (same three), **ML ensemble**
   (average of the two "auto" models; the betting model). None of them sees odds.
6. The **selected-pick correction** (`picks`) turns the model's own chance (before the pattern corrector and the
   forward test's temperature, which only change the shown predictions) into the chance the strategies bet with,
   while it is confirmed on the live picks (phase 10); otherwise they bet with the shown chance.
7. *Stake prices* (helper) only come in now: value = corrected chance × Stake price − 1; strategies apply their limits.

**football-data.org bug:** it *was* collecting (36 responses: squads + 3 seasons of matches for PL, Championship,
La Liga, Serie A, Bundesliga, Ligue 1 and the Champions League), but (a) `app.data_sources` listed it as
`football_data` while the collector stores it as `football_data_org`, so the Data sources card showed 0 / "Never";
(b) only the squad lists were read; the match lists sat unparsed; (c) the current season's match lists were fetched
once (26 Nov) and never again. Fixed:
- Data sources card uses `football_data_org` (and now lists OpenLigaDB).
- `backend/collector/fdorg_matches.py`: clubs are matched once per league and season (only that league-season's clubs
  are candidates; all 145 matched, relegated clubs included), then
  - **final scores** for our league matches every automation cycle (`results.cycle`, source `football-data.org`;
    only fills missing scores, disagreements counted; first dry run agreed on all 72 recent matches);
  - **European games** (`load_europe`, 652 club-matches 2024 → Jan 2027) → feature group **`europe`**: days since /
    until the club's nearest Champions League game (capped at `features.europe.days_cap`), CL games in the last
    `recent_days`, points and goal difference per CL game recently. NaN outside the period the data covers. Off by
    default; the weekly retrain's auto-selection tests it and keeps it only if it lowers log loss.
    **First A/B test (2026-12-04, the auto-selection's quick XGBoost backtest, 2024/25 on, 8,886 matches, news on as
    live):** coverage 95%; log loss 1.01675 without, 1.01685 with: **no gain yet** (needs 0.0003), so it stays off
    until a retrain finds it helps (only 3 seasons of CL data; 1,142 test matches had a CL game within 30 days).
- The current season's match lists have their own collector kind `current_matches`, re-fetched every 6 h
  (`refresh_days = { teams = 7, current_matches = 0.25 }`; fractional days now allowed). Older seasons are not re-fetched.
  Planner tasks that already exist now take the planner's kind/label (so last season's list stops refreshing in July).
- Europe metrics added to the match analysis window (`[[analysis.metrics]]`, group "Europe").

**Live analysis page** (Betting → Live analysis, `/live`; `GET /api/live`, `GET /api/live/{id}/explain`; settings `[live]`):
the data feeding the models (counts per source, animated), a 5-step pipeline strip, and an auto-playing walk-through of
every upcoming match the helper has linked to Stake (`stage_seconds` per step; pause, previous/next, "Show all",
"Full analysis" opens the existing match window):
1. *What the prediction is based on*: share of the XGBoost model's reasoning by kind of data, from XGBoost's own SHAP
   contributions (`pred_contribs`) on the saved live inputs, with the feature groups blanked exactly as the live model
   saw them (global or league-tuned booster as "auto" chose).
2. *Strongest reasons*: the inputs that pushed most towards the home or away win, with their values.
3. *Every model's chances*: animated home/draw/away bars for all 10 models, ★ = the betting model.
4. *Chance vs Stake's price*: the model's chance, the corrected chance and Stake's implied chance per selection.
5. *Decision*: best value on the match, what the latest strategy cycle did, the only-very-sure rule when active.
Animation library: **Motion** (`motion`, open source, MIT; npm). Plain-words labels for every model input:
`describe()` in `routes_live.py`.

**What it showed on 2026-12-04 (40 Stake-linked matches):** the correction pulls the ensemble's chances down hard
(e.g. Boulogne 39% → 31% vs Stake's 46%), so almost every match shows negative value; Stake prices exist for 1X2
only (294 upcoming outcomes) — Over/Under 2.5 has 2 and BTTS none, because the helper's price refresh only asks for
the `winner` group (`stake.price_refresh_groups`; the goal markets were added later that day).

**Read-only preview of a branch:** `SA_BACKGROUND=0` starts an API without the automation loop and collector, so a
second copy (e.g. port 8010, dashboard with `SA_API_PORT=8010 SA_DASHBOARD_PORT=5180`) never bets, settles or
collects alongside the main one.

Tests: `tests/test_europe_and_live.py` (parsing ignores odds, Europe features point-in-time and capped, group switch,
collector kinds/refresh, provider names, plain-words labels for every input).

### API-Football Pro used in full, and ClubElo (2026-12-04)
The owner bought API-Football **Pro for one month** (until 2027-01-04: 7,500 requests/day, 300/minute, every season)
and asked to exploit it fully, and to add ClubElo.

**Collection** (`backend/collector/`, settings `[collector.providers.api_football]`):
- Seasons come from `first_season = 2015` up to the current one (no fixed list). For each of the 10 leagues and
  each season the planner asks for the fixture list and the injury list. The current season has its own kinds
  (`current_fixtures`, `current_injuries`), re-fetched about hourly and every 6 h (`refresh_days`).
- **Match details in batches**: one `fixtures?ids=a-b-…` request returns up to 20 finished matches with team stats
  (incl. xG), every player's stats and rating, lineups and events. `expand_followups` queues a `fixture_details`
  task for every finished fixture not yet asked for, newest season first. About 2,000 requests cover all
  ~40,000 matches since 2015, so the whole back-fill takes about a day of budget.
- The free plan's per-fixture tasks (11,490 xG + 11,270 player stats still pending) are marked `superseded`.
- **Coach histories** (`coachs?team=`) for every club we track, weekly.
- The queue is re-planned every `collector.replan_minutes` (20), not daily. The last `backfill_reserve` (400)
  requests of the day are kept for the refresh kinds, so the hourly current-season lists always run.
- `predictions` joined the forbidden endpoint words: API-Football's own predictions may lean on bookmaker prices.
- The daily budget was raised to 7,300 on the Data sources page (DB state; settings default is the same).

**Making the month count (owner, 2026-12-04, later):** Pro ends 2027-01-04 and won't be renewed, so no request
may be wasted, and only the leagues we bet on are collected. Changes:
- **Season order:** 2026/27 first, then 2025/26, then 2024/25 (`core_seasons = 3`), each finished before the next
  one starts: task priority = base + season rank × `season_priority_step`. Older seasons only run after everything
  else (`older_seasons_after`). Pending tasks follow a changed order at the next re-plan.
- **Coverage first:** `leagues?id=` (one request per league, weekly) says what API-Football holds per season.
  Injury lists without coverage are marked `skipped` (e.g. Segunda División has injuries only for 2025/26), and
  match details are only asked for where details exist. On the first Pro morning ~140 requests went to injury lists
  of old seasons that came back empty; that can't happen any more.
- **Per club** (clubs in our leagues during the core seasons only; others `skipped`): coach history, current squad
  (age, position, number), transfer history; then the **injury history** of every squad player (`sidelined`,
  20 players per request). Squads, transfers and sidelined are stored raw for now (parsers are a next step).
- **Follows the plan by itself:** every re-plan reads `/status` (free): its daily limit caps the budget, and the
  per-minute limit from response headers sets the pace (`rate_share`). When the plan drops to free on 2027-01-04
  the collector slows to the free limits, and current-season requests come back "not in plan" and are marked
  unavailable. ESPN, football-data.org, OpenLigaDB and football-data.co.uk stay the sources for current data.

**Parsing** (`backend/collector/af_details.py`): details become team stats on our matches (`team_match_stats`,
`af_*`, the same as before) and one row per player per match in the new table **`af_player_matches`** (minutes,
rating, started, position, all numeric stats as JSON; API-Football ids, mapped to ours when features are built).
`reparse_stored()` rebuilds both from the raw store. It was run once for the 400 answers collected on the free
plan (12,390 player rows). The current fixture lists are also a **results source** ("api-football", in
`backend/results.py`), so second divisions settle within the hour too.

**New input groups** (`backend/models/extra_inputs.py`, settings `features.af_players`, `features.coach`,
`features.clubelo`; Training page switches; point-in-time, never odds; all off by default until auto-selection
tests them):
- **Player ratings** (`af_players`): the team's minutes-weighted player rating over its last 5 matches; the
  regulars' strength (11 players with most minutes over the last 10 matches, each rated by his last 10 ratings,
  shrunk toward the average rating); the same with the players on API-Football's injury list for that fixture
  replaced by the next regulars; and the share of the regulars' minutes that are missing. Player data older than
  120 days counts as unknown.
- **Coach** (`coach`): days the current coach has been in charge (capped at 1,000) and coach starts in the past year.
- **ClubElo ratings** (`clubelo`): each club's ClubElo rating the day before the match, and the difference.

**ClubElo** (`backend/collector/clubelo.py`, provider `clubelo`, CSV answers kept as text): a daily snapshot of every
club, then the full history of each club in our five countries (two divisions), weekly. Clubs are matched by name
inside their country (settings `aliases` for leftovers; `unmatched_clubs()` lists them). **Two open points:**
api.clubelo.com timed out all day on 2026-12-04 (DNS fine, no answer on port 80; the site itself is behind
Cloudflare), so nothing is collected yet. Its method page couldn't be read either, so whether the ratings use
bookmaker odds is unchecked. Until someone confirms it uses match results only, `verified_odds_free = false`
keeps the input blank (and so never auto-selected).

**Database:** migration `a3c5e7f9b1d2` (af_player_matches) branches from `e7a3c5b9d1f4`, in parallel with the
pattern-finder migration `f9b1d3e5a7c2` (PR #48). `start.ps1` runs `alembic upgrade heads`, so both apply.

Tests: `tests/test_collector.py` (seasons and kinds, batching, superseding, reserve, details parsing, CSV),
`tests/test_extra_inputs.py` (point in time, missing players, shrinkage, coach, ClubElo lag and gate).

### API-Football: what it collected, is it right, and the models using it (2026-12-05)
The owner asked about the API-Football card ("Queue 3,854 of 3,854 collected, 0 waiting", full yellow bar): what a
full queue means, how to see everything collected, whether it is right, and to make the models use it best.

**The card.** The queue counts *requests* the collector planned (`collector_tasks`: a fixture list, an injury list,
one batch of 20 matches' details, a club's coach history...): total = pending + done + failed + unavailable; skipped
(no coverage, club not in our leagues) and superseded (the free plan's 22,760 per-match tasks, replaced by batches)
are left out. **A full bar = everything planned has been fetched, the back-fill is finished**, not an overflow. It
was amber only because it reused the daily-budget meter (amber = budget used up); the queue bar now stays green and
says "all done". New tasks join as matches finish. "max 7500 on the free plan" now says "current plan".

**Coverage page** (`/sources/api-football`, link "See everything it has collected" on the card; API
`GET /api/collector/api-football/coverage[?fresh=true]`, `backend/collector/af_coverage.py`, cached
`collector.coverage_cache_minutes`): a league × season grid per kind of data (linked to our matches, team stats, xG,
player ratings, full lineups, injury lists; green complete at `ui.coverage.full_share`, amber partial, grey none,
"—" no such season), a season-by-season table per league (incl. coach/squad/transfers per club), totals, and
"Is it landing on the right teams?" (duplicates, split clubs, our teams without an API-Football club, provider clubs
not linked). Counted straight from the database, ~4 s.

**Data check (2026-12-05), all 10 leagues 2015/16 to now:**
- 43,320 finished API-Football fixtures; every one of our finished matches has its fixture except ESP2 and ITA2
  2015/16 (API-Football has no such season: their fixture lists come back empty) and 42 ESP2 2017/18 matches (see
  Leonesa below). Unlinked API-Football fixtures are promotion/relegation play-offs we don't hold.
- Team stats (shots, shots inside the box, possession, passes, corners): ~100% of matches since 2015/16 except
  ITA2 2016–2018 and ESP2 2015 (gaps of API-Football's). Player ratings and stats: 41,012 matches, 1.47M
  player-match rows, 20,183 players; none for Ligue 2 / 2. Bundesliga 2015/16 and Serie B 2016–2018 (API-Football
  says it has none), partial Ligue 2 2016/17. Full lineups (22 starters) for most matches. **xG only from 2022/23**
  (half that season) in the top divisions and the Championship; second divisions only from 2025/26 (part).
  Injury lists from 2020/21 in the top divisions and the Championship; second divisions only in 2025/26 (part)
  and **none for their current season**. Coaches, squads and transfers: 100% of the clubs of the 3 newest seasons
  (6,901 squad players, 4,071 injury-history entries).
- **No duplicates**: no match of ours linked to two fixtures, no team of ours to two API-Football clubs, no player
  twice in a match. The 4 refused API-Football clubs (Saarbrücken, Rot-Weiß Essen, Rouen, Villefranche) are
  third-division play-off opponents, correctly not linked.
- **Spot checks** against known matches: Man City 3-1 West Ham (2024-05-19: Ortega in goal, Foden 2 goals,
  rating 9.9, xG 2.04–0.36), Real Madrid 0-4 Barcelona (2024-10-26: Lunin and Iñaki Peña in goal, Lewandowski and
  Raphinha 8.5), Leverkusen 2-1 Augsburg (2024-05-18): scores, starting XIs and xG all right.
- **One real collision: "Leonesa" (team 108, ESP2 2017/18) and "Cultural Leonesa" (125, 2025/26) are one club**,
  stored twice because football-data.co.uk renamed it. Its 2017/18 history was cut off from the club (Elo, form) and
  its 42 API-Football fixtures were unlinked. **New self-healing** (`backend/identity/team_merge.py`): after every
  API-Football fixture list, unlinked finished fixtures are compared with our matches (same day ±1, same opponent,
  same score); a team of ours with ≥ `identity.split_min_matches` (5) such votes for one API-Football club, no
  API-Football club of its own and never in the same competition season as that club is merged into it (matches,
  lineups, stats, news, player clubs, provider mappings; the old name's football-data.co.uk mapping now points to
  the kept team, so re-imports land there), then the waiting fixtures are linked. Found exactly this one pair
  (42 of 42 votes). The live merge was left to the app (the session's direct database write was refused by
  the permission check); it runs at the next hourly current-fixture refresh after the restart, and the coverage
  page shows "Being fixed" until then.

**New input groups** (`backend/models/extra_inputs.py`; settings `features.af_stats`, `features.af_xg`,
`features.af_absences`; Training page switches; point-in-time: every value from strictly earlier matches, injury
lists and lineups are published before kickoff; never odds):
- `af_stats` "Match stats form (API-Football)": exponentially weighted (half-life 6 matches) shots inside the box,
  all shots, possession and pass accuracy, for and against. Blank when the last match with stats is > 120 days old.
- `af_xg` "xG form": xG for/against and goals − xG scored (finishing) and conceded (goalkeeping), same weighting.
- `af_absences` "Missing key players": regulars (as in `af_players`) on the fixture's injury list, out and doubtful,
  the minutes-weighted rating above average they take away and the best of them. **Blank, not zero**, in league
  seasons without injury lists and after a league season's last listed fixture (e.g. once Pro ends).
- `af_lineup` "Announced lineup": the announced XI's pre-match ratings vs the usual XI and regulars left out.
  Lineups come out ~1 h before kickoff, after our live predictions, so it has `report_only = true`: auto-selection
  tests and reports it but never keeps it. Fetching confirmed lineups before kickoff would change that (Pro only).
- `coach` (coach changes / days in charge) already existed and was kept by run #9.

**Auto-selection now scores every market:** `select_feature_groups` reports held-out log loss for 1X2, O/U 2.5 and
BTTS per group and keeps a group when the mean gain over `training.auto_select_markets` reaches
`auto_select_min_gain` (before: 1X2 only, though the strategies bet all three). The Training page's "Which data
helped" table shows the three columns.

**Held-out result (2026-12-05; XGBoost global, walk-forward, seasons 2024/25 to now, 44,200 matches, each group
alone vs no extra group; lower is better; changes under ~0.001 are within chance):**

| Group | Coverage | 1X2 | O/U 2.5 | BTTS | Mean change | Kept |
|---|---|---|---|---|---|---|
| none (baseline) | | 1.01745 | 0.68399 | 0.68728 | | |
| **af_stats** (new) | 100% | 1.01719 (−0.0003) | **0.68205 (−0.0019)** | 0.68636 (−0.0009) | **−0.0010** | **yes** |
| players | 98% | 1.01687 (−0.0006) | 0.68349 (−0.0005) | 0.68696 (−0.0003) | −0.0005 | yes |
| coach | 99% | 1.01661 (−0.0009) | 0.68360 (−0.0004) | 0.68710 (−0.0002) | −0.0005 | yes |
| af_lineup (new, report only) | 100% | 1.01714 (−0.0003) | 0.68339 (−0.0006) | 0.68739 (+0.0001) | −0.0003 | never |
| af_players | 100% | 1.01740 (−0.0001) | 0.68356 (−0.0004) | 0.68723 (−0.0001) | −0.0002 | no |
| af_xg (new) | 78% | 1.01711 (−0.0003) | 0.68391 (−0.0001) | 0.68722 (−0.0001) | −0.0002 | no |
| af_absences (new) | 77% | 1.01753 (+0.0001) | 0.68383 (−0.0002) | 0.68705 (−0.0002) | −0.0001 | no |
| news | 100% | 1.01733 | 0.68388 | 0.68724 | −0.0001 | no |
| europe | 95% | 1.01732 | 0.68399 | 0.68728 | −0.0000 | no |
| injuries | 66% | 1.01771 (+0.0003) | 0.68383 | 0.68745 | +0.0001 | no |
| team_stats (ESPN + xG) | 100% | 1.01984 (+0.0024) | 0.68417 | 0.68711 | +0.0008 | no |

Together: players + coach 1.01689 / 0.68352 / 0.68685 → **+ af_stats 1.01585 / 0.68150 / 0.68663** (−0.0010 1X2,
−0.0020 O/U, −0.0002 BTTS); + af_xg on top 1.01518 / 0.68198 / 0.68661 (1X2 better, O/U worse: a wash). The real
training run decides with the same test. xG adds little over shots inside the box, probably because it exists for
only 3–4 seasons; re-test as it grows. Market (closing prices) is still ~1.006 on 1X2, so this narrows the gap but
doesn't close it.

**After Pro ends (2027-01-04):** all these inputs come from data already stored, so history stays. For the current
season the free plan returns nothing: `af_stats`, `af_xg`, `af_players` and `af_absences` go blank (NaN; the models
handle missing values) for new matches once a team's last API-Football match is older than `max_age_days`, and
auto-selection drops them when their coverage of the tested seasons falls. Nothing crashes. Keeping them alive
needs another source of team stats (ESPN's scraper has shots/possession for some leagues).

Tests: `tests/test_af_data.py` (point in time, stale/blank cases, absences unknown without lists, lineup vs usual
XI, per-market selection and report-only, split-club merge and its same-season guard, coverage counts, route).

### API-Football Pro used fully: every useful endpoint (2026-12-09)
The owner said API-Football wasn't used fully: on 2026-12-08 the queue was empty (everything queued was done) and
only about 60 of the 7,500 daily requests were used. Audit: we collected fixture lists, injury lists, batched match
details (stats, xG, players, lineups, events), coverage, coach histories, squads, transfers and injury histories of
the core-season clubs. Now the collector also asks for (all in `[collector.providers.api_football]`, each with its
own kind, endpoint, priority and refresh rule; every season back to `first_season`, newest first):
- **Per league and season** (`season_endpoints`): `teams` (clubs and venues), `fixtures/rounds`, `standings`,
  `players` (every player's season stats, every page: page 1 says how many), `players/topscorers`, `topassists`,
  `topyellowcards`, `topredcards`. `needs` skips seasons API-Football's coverage says it has no such data for. The
  current season has its own `current_*` kinds, fetched again (standings twice a day, team stats and top lists
  daily, players and clubs weekly).
- **Per club and season** (`team_season`): `teams/statistics` for every club in each league-season's fixture list.
- **Per club**: coach histories and transfers now for **every club in our leagues since 2015** (`clubs = "all"`),
  squads still for the core seasons' clubs.
- **Head to head** (`fixtures/headtohead`) for each pair of clubs meeting this season (older meetings, cup ties).
- **Trophies** of every coach in the coach histories and every squad player (20 ids a request).
- **API-Football's predictions** for our matches within 2 days: **stored only**, never parsed, never a model input
  (`stored_only_endpoints` lets exactly `predictions` past the forbidden words for API-Football only; a test fails
  if any model module mentions the kind). Odds endpoints stay refused.
- Not asked for: odds (owner rule), `venues` (the `teams` answer carries every venue), `players/profiles` and
  `players/teams` (careers; the season pages and transfers cover our leagues), countries/timezones.

**Parsed** (`backend/collector/af_season_data.py`, migration `a7c9e1b3d5f7`, which also merges the two Alembic
heads): `af_teams`, `af_venues`, `af_standings`, `af_team_seasons` (every number flattened), `af_player_seasons`,
`af_season_leaders`, `af_coaches` + `af_coach_spells`, `af_trophies`. Answers are parsed when they arrive and caught
up from the raw store each re-plan (`catch_up`, cursor in `app_settings`), so the 229 coach histories stored before
are in too. **Not yet a model input:** standings and season stats are end-of-season totals, so a model may only use
a *previous* season's values (e.g. last season's table as a prior) — that is the next step for the model work
(phase 5 runs in its own session, so model code was left alone).

**Budget:** while a paid plan is active the whole quota is used: `daily_budget` = the plan's `limit_day` from
`/status` less `quota_headroom` (50), capped by the owner's budget on the Data sources page (7,500). Requests other
clients of the key used today count too (`/status` `current` and the remaining-requests header), so the plan's
quota is never exceeded. After Pro: `budget_after_pro` (90). The back-fill is about 10,000 requests (1–2 days);
then the current season's refreshes use a few hundred a day.

**Page:** "What API-Football has collected" shows Standings, Team season stats, Player season stats (pages) and Top
lists per league × season, and a new card "What is in, and what is still to collect" (requests in / waiting /
retrying / not offered per kind, days left at today's budget, and the Pro end date).

Code review phase 6 items covered: **D2** (age limit on kick-off lists; the fallback kick-off source is still to
do), **D9** first row (reserve capped at a share of the budget). Not covered: M3, D6, D8.

### Pattern finder: the models learning from their own mistakes (2026-12-04)
Owner's request: "make the ML models self improve over time by making a model which goes through all the matches and
finds patterns". Built end to end; **Patterns** page (Analysis section) and a new step on Live analysis.

**What it does** (`backend/models/patterns.py` = maths, no DB and no odds; `backend/patterns.py` = runs, storage, live):
1. *Data:* every finished match the betting model (`ml_ensemble`, `patterns.model` empty = `strategies.default_model`)
   predicted out of sample: its walk-forward backtest (each season predicted by models trained only on earlier
   seasons) plus its locked forward-test predictions, joined to the point-in-time features. Never odds.
2. *Segments:* 27 "facets" in `[[patterns.facets]]` (league, division, season stage, month, Elo gap, the model's own
   favourite and confidence, rest and rest difference, Champions League games just before/after, promoted / relegated
   sides, form, head to head, news mood, missing regulars, expected scoring, league scoring this season), each bin
   alone and every pair of bins from two facets.
3. *Tests:* per segment and selection (home / draw / away, over 2.5, both score): gap = happened − said, and
   z = (Σy − Σp)/√Σp(1−p). **Benjamini–Hochberg** keeps the false discovery rate at `patterns.fdr` (5%) over all
   tests; gaps under `min_gap` (2 points) are ignored; a pair must be `pair_min_extra` further off than each half.
4. *Out of time:* found on the earlier seasons, a pattern is only **confirmed** if it still holds on the latest
   `confirm_seasons` (2): same direction, BH at `confirm_fdr` among the found ones, and the shift learned on the earlier
   seasons must lower log loss on the later ones.
5. *Remembered:* tables `pattern_runs` (each run: counts, walk-forward test, decision with numbers, live corrector),
   `patterns` (one row per pattern: first found / first confirmed, times found / confirmed, status confirmed →
   candidate → faded / dropped, acted on), `pattern_findings` (each run's numbers per pattern). Migration
   `f9b1d3e5a7c2`.
6. *Corrector:* a small regularised softmax on the model's own log chances, η_k = s·log p_k + c_k + Σ w_j·[pattern j],
   with priors s≈1, c≈0, w≈0 (`patterns.corrector`), so with no evidence it changes nothing. **Tested walk-forward**
   on the latest `eval_seasons` (3): for each season, patterns mined and corrector fitted on earlier seasons only,
   then scored on that season. **Adopted per market** only if held-out log loss drops by `adopt.min_gain` (0.0003),
   calibration error gets no worse and it is better in at least 2 of the 3 seasons. Every decision is stored with
   its numbers (Patterns page "Does the corrector beat the model as it is?" and run history).
7. *Live:* `apply_live` (called by `ml_live_predictions` and at the end of training) changes the betting model's
   live chances **only in adopted markets** and records, per upcoming match, the raw and corrected chances and the
   patterns that apply with their effect in points (`app_settings.pattern_live`). The forward test keeps the
   pre-corrector chance (`raw.pattern_raw`) so later runs learn from the model itself.
8. *Feature search:* when a confirmed pattern rests on an input group the live models don't use, it is proposed
   (`app_settings.pattern_proposals`) and the next training's auto-selection tests it. New candidate group
   **`context`** ("Season context": `home/away_promoted`, `home/away_relegated`, `league_goals_season`; built in
   `features._season_context`, point-in-time) is only tested when proposed (`patterns.proposal_groups`).
9. *Runs by itself:* at the end of every training run (inside it, `training._patterns`), and from the automation
   loop at least daily or after `remine_after_new_results` (50) newly settled forward matches
   (`python -m backend.patterns --run-id N`, log in `data/patterns/`); when a run finishes the loop refreshes live
   predictions at once. Patterns page "Run now" starts one by hand (about 5 min: the feature build takes ~4).

**First real run (#1, 2026-12-04, 32,008 matches 2018/19–2026/27):** 9,430 segment tests on 2018/19–2024/25,
**33 patterns found, 0 confirmed** on 2025/26–2026/27. The strongest found ones were Over 2.5 under-rated late in the
season and in May (said 48%, happened 53%), promoted home sides over-rated early in the season, 2. Bundesliga goals
under-rated; none held up on the later seasons (the "fix" learned earlier hurt log loss there), so the ensemble already
handles them or they were chance. **Walk-forward corrector test** (8,886 held-out matches, 3 seasons):
- 1X2: 1.01651 → 1.01664 (worse), better in 1 of 3 seasons → **not adopted**;
- Over/Under 2.5: 0.68346 → 0.68321 (−0.00025, bar 0.0003), calibration error 2.2% → 1.6% → **not adopted** (close);
- BTTS: 0.68699 → 0.68654 (−0.00045), calibration error 2.1% → 1.5%, better in 3 of 3 → **adopted**.

With no confirmed pattern, the adopted BTTS correction is the corrector's overall recalibration (the ensemble's BTTS
chances were slightly too flat), not a segment effect. Small, honest gain; it does not close the gap to the market.

Tests: `tests/test_patterns.py` (BH, planted pattern found and confirmed / not confirmed when it disappears, pairs
must beat halves, corrector ≈ identity on a calibrated model and learns a planted shift, walk-forward only uses
earlier seasons, adoption rules, prices refused, season-context features point-in-time, context group only tested
when proposed).

### Bet slips page: how each slip is built and why each match was picked (2026-12-04)
Owner's request: a page with the same animations as Live analysis that shows the bet slips being generated and why
those matches were selected ("Stake lists more than 700 soccer matches... I need to know why you picked those
matches. Make sure the correct data is being used").

**Page** (Betting → Bet slips, `/slips`; `GET /api/slips`; settings `[slips]`): pick a strategy (all non-archived
ones, on or off, labelled paper / approve / auto) and watch it narrow Stake down to its legs:
1. *Data checks strip*: Stake fixtures the helper captured (not kicked off), simulated (SRL) games excluded, leagues
   we don't model, fixtures not linked to our matches, real linked matches, how many Stake prices are fresh.
2. *Animated funnel*, one stage at a time (`slips.stage_seconds`): captured → real football in our 10 leagues →
   linked to one of our matches → predicted by the strategy's model inside its window → with a fresh, open Stake price
   → with value after the pick correction → passing every rule of the strategy → in the slip. Next to each stage:
   how many were removed and why.
3. *The slip*: legs drop into a slip card (match, league, kick-off, pick, Stake price and its age, the model's own
   chance → corrected chance, value), then combined price, combined chance (legs independent), value, stake from the
   strategy's sizing (pot %, Kelly or ladder), returns, expected profit, and what would happen (paper / waits for
   approval / sent automatically; Stake execution on or off). With no slip right now: the strategy's own reason and
   the slip it made most recently with each leg's result.
4. *Why this match* (click a leg): every rule it passed with its numbers, and the model inputs that pushed most for
   and against that exact pick (XGBoost's own contributions, the same explanation as Live analysis).
5. *Why not these*: the strongest rejected selections and the first rule each failed (no value, value removed by the
   pick correction, chance outside the band, odds outside the range, not very sure, or not the best combination).
6. *Every selection, counted*: one row per selection the model has a chance for; each removal is counted once at the
   first rule it fails, so the rows add up. Then the Stake fixtures left out with examples, and the latest slips made.

**Same code as the autopilot, nothing re-implemented:** `backend/slips.py` calls `plan()` from
`backend/strategies/engine.py` with a `trace`. `gather_candidates` records what became of every selection, and
`core.ineligible_reasons` now lists every rule a selection fails (`eligible` = no reasons, same behaviour as before).
`plan` also returns the pool it chose from and what only-very-sure mode removed. Previews, Autopilot and real cycles
don't pass a trace and are unchanged. Read-only: the route rolls its session back.

**Correct data, checked on 2026-12-04:**
- The helper stores only the Stake pages it reads (our 10 leagues' tournament pages every 20 minutes, plus pages
  the owner opens), so ~110 upcoming fixtures are captured, not Stake's 700+. Everything not captured is never
  considered.
- **Simulated games:** Stake's "Simulated Reality League" fixtures ("Ligue 1 SRL", "FC Toulouse SRL - Paris
  Saint-Germain SRL") never matched a league (exact tournament names), so they were never linked. Now it is explicit:
  `is_simulated` (`backend/execution/stake_parse.py`, words in `stake.simulated_markers`, whole words) keeps them out
  of `league_code`, and `leg_problem` in `backend/execution/bettable.py` refuses any simulated price before a slip is
  built and again before a real bet is sent ("simulated (SRL / virtual) fixture, not a real match").
- **Bug fixed: Segunda División was never linked or bet.** Stake calls it "La Liga 2", but ESP2's `stake_names` only
  had "laliga 2", so its 10 upcoming fixtures counted as a league we don't model. "la liga 2" was added. Stored
  fixtures get their league at the next helper price refresh (or by re-parsing, `reparse_raw` in `stake_link.py`).
- Prices: only open outcomes refreshed in the last `strategies.real.price_max_age_minutes` (45) are used for real
  money (paper: `stake_price_max_age_hours`), and the page shows each leg's price age and the skipped prices.
- What it showed: 110 captured → 88 real in our leagues (2 SRL, 2 basketball, 18 untracked incl. La Liga 2 before
  the fix) → 83 linked → 81 predicted → 76 with a fresh price → 2 with value after the correction → 0 passing every
  rule. The Compounder (on, auto) is waiting for bet #17; nothing else would bet. The pick correction (147 settled
  picks) removes most of the value the raw models see (e.g. Tottenham to win: +16.9% raw, −0.3% corrected).

Tests: `tests/test_slips.py` (fixture groups; SRL never gets a league or a bettable price; the correction is told
apart from "no value"; on a test database the Stake funnel adds up, every stage is a subset of the one before, the
selection rows add up, and an SRL fixture wrongly linked to a real match with the best price never becomes a leg).

### The Odds API: market prices, a sharp reference and closing-line value (2026-12-04)
Task (from the edge reality check): a sharp reference price and CLV tracking to judge whether picks really beat
the market, and Over/Under 2.5 and BTTS prices, which Stake's price refresh doesn't fetch. **Prices only, never a
model input** (§5.0): `tests/test_odds_firewall.py` now also forbids model code from importing
`backend.collector.odds_api`, and `assert_features_odds_free` is unchanged.

**Collection** (`backend/collector/odds_api.py`, provider `odds_api` in the API collector, settings
`[collector.providers.odds_api]`, sport keys in `[[leagues]] odds_api`). Free plan: **500 credits a month**
(1 credit per market per region; checked 2026-12-04: 500 left, then 498 after one test call).
- Per league, the upcoming match list (`/events`, free) every 6 h. Matches are tied to ours by both team names
  within the league and ±1 day (same rule as the Stake fixtures); placed team names are remembered as `odds_api`
  team mappings, so later matches link exactly (`provider_entity_mappings`).
- Per league, prices (`/odds`, markets `h2h,totals`, region `eu` = 2 credits for all of the league's matches):
  queued by `plan_due` only when the league's next kickoff is near (`odds_refresh`: ≤2 h → hourly, ≤24 h → every
  6 h, ≤72 h → daily, further out never), soonest first.
- BTTS is only on the per-match endpoint (1 credit each): fetched for Stake-linked matches within 24 h of kickoff,
  at most `btts.max_per_day` (8) a day.
- **Quota:** usage is counted in credits (the `x-requests-last` header), and today's allowance is (credits left from
  `x-requests-remaining` − `quota_reserve`) ÷ days to the monthly reset (`quota_reset_day`), capped by the daily
  budget (40). Free kinds (match lists) still run once the credits are spent. The key is added to the query string
  only when sending; it is never stored with the request. The Data sources page shows credits and today's share.
- Only an exempt `price_source` provider may ask for odds endpoints (`check_endpoint(endpoint, provider)`); every
  other provider is still refused.
- Raw answers first (`raw_provider_observations`), then parsed into `odds_quotes` with **source `odds_api`**:
  bookmaker `pinnacle` (the sharp price), `avg` (market average) and `max` (best price), markets `1x2`, `ou25`
  (only the 2.5 line), `btts`; exchanges are left out of avg/max. `is_closing = false` is the latest price, written
  only before kickoff, so after kickoff it is the last pre-kickoff price; `finalise_closing` (every re-plan) copies it
  to `is_closing = true`: the **closing price**. `odds_api.reparse_raw` re-reads every stored answer.
- Seen on a real EPL answer: ~20 bookmakers per match, 1X2 complete; **Pinnacle's main goals line is often 2.75 or
  3.0, not 2.5** (4 of 20 matches had a Pinnacle 2.5 price), so the O/U sharp price is often missing and the fair
  chance then comes from the market average.

**Where the prices are used** (`backend/evaluation/reference_prices.py`):
- **Live analysis**: every selection shows the sharp price with its fair chance (margin removed; blue line on the
  bar), the best price and the market average. Where Stake has no price (O/U, BTTS), the market average is shown and
  valued, marked "paper only". New data card "Market prices".
- **Paper strategies, Value bets, match window**: `market_prices` (the paper payout when Stake has none) now prefers
  The Odds API's market average (all three markets) while it is younger than
  `strategies.reference_price_max_age_hours`, else football-data.co.uk's (`strategies.paper_price_sources`).
  **Real bets still require a Stake price**; `backend/execution/bettable.py` is unchanged.
- **Results page, closing-line value**: new card (legs with a closing price, average CLV = price ÷ closing price − 1,
  share that beat the close, value at the close = price × fair closing chance − 1), a CLV column in every group
  table, and close price + CLV per leg. Closing line = Pinnacle, else the market average (`[clv]`).
- Backtests and the edge reality check keep reading only football-data.co.uk prices
  (`evaluation.backtest_price_source`), so the new rows can't change them.

**To check over the next weeks:** CLV needs matches to kick off after their prices were fetched, so the card fills
from the first matchday after the provider is switched on. Consistently negative CLV = the picks take worse prices
than the market settles on (no edge yet), whatever the short-run win/loss record says. If 500 credits a month is
too few (each league-matchday costs ~6–12 credits), the paid plans raise `monthly_quota`; nothing else changes.

**Collector unstuck (found while switching The Odds API on):** since 14:43 UTC on 2026-12-04 no provider had
collected. API-Football listed one player twice in a Serie B match, the player-stats insert failed ("ON CONFLICT
cannot affect row a second time"), the task stayed pending, and because the collector runs providers in turn every
pass hit the same error. Fixed: `af_details.player_rows` keeps one row per player (most minutes), and a task whose
answer can't be stored now counts as a failed attempt (`mark_attempt_failed`, failed for good after
`collector.max_attempts`) instead of stopping the loop.

**Is it working? (owner's question, 2026-12-04):** the Data sources page and the Scraper page now say so plainly.
- *Data sources*: every provider card ends with a health line from `engine.health`: Working (fetched recently),
  Up to date (nothing waiting), Waiting (budget used / paused until a time), **Failing** (the provider isn't
  answering or refuses, with the error) or **Stalled** (requests waiting and budget left, but nothing fetched for
  `collector.health.stalled_minutes` while the collector has been running that long: the 14:43 UTC case above).
  Under the collector switch: when the collector last went round all providers, or the error that stopped it
  (`engine.LOOP`). The time of the last request now comes from the database after a restart, so a fresh start no
  longer says "Starting…" forever.
- *Scraper*: one line per automatic job (recent results + upcoming matches, ESPN news, RSS news) from
  `scraping.auto.health`: OK with the last run and items, **Overdue** (`scraper.health_grace_minutes` past due) or
  **Failed**. "Pages refused" counts HTTP 4xx answers (news sites blocking feed readers, normal); redirects don't count.
- **ClubElo (checked 2026-12-04, evening):** clubelo.com answers, but api.clubelo.com (the CSV API) times out on
  http and https. Its card now shows "Failing: Network error…". Nothing to fix on our side; it retries daily.
  **Re-checked 2026-12-05:** still no answer from the owner's PC (37.128.134.74:80 times out), and from outside
  the owner's network the connection is refused too, so the service itself is down, not blocked here. The C#
  library the owner found (github.com/19bibo85/ClubElo.API) calls the same `http://api.clubelo.com/API` address,
  so it can't help while the server is down. Our own Elo (`backend/models/elo.py`) covers the same idea meanwhile.

Tests: `tests/test_odds_api.py` (parsing incl. the 2.5 line only and no exchanges, BTTS, refresh tiers, credits
spread to the reset, costs, only the price provider may ask for odds, quota/key errors, fair chances and CLV; on a
test database: linking + team memory, prices stored, nothing written after kickoff, closing copied, CLV, unsure
matches not linked, prices queued by kickoff with no key in the stored parameters).

### One log for the whole app: Logs page and the salog log window (2026-12-05)
The owner wants to see where things go wrong without anyone digging through console windows or database rows.
- **Store: the `log_events` table** (migration `d1e3f5a7b9c2`). One row per event: time, level, component
  (api, automation, results, strategies, stake, helper, training, patterns, scraper, collector, forward,
  predictions, evaluation, startup, logs, database...), message, process and pid, run / order / match / bet ids,
  extra details (JSON) and the traceback. Chosen over log files because every process (API, training, pattern
  and scrape subprocesses, start.ps1/stop.ps1, the Stake helper) writes to one place, and the Logs page, salog
  and the health checks filter it with plain SQL next to the tables it describes (training_runs, stake_orders).
- **Writing** (`backend/core/eventlog.py`): a logging handler installed once per process (`eventlog.setup`): at
  API start-up (lifespan, plus an asyncio handler for errors in unawaited tasks and a watch on the automation
  and collector loops), and in the training, pattern and scraper subprocesses (with their run id on every event).
  `emit` only puts the event on an in-memory queue; a daemon thread writes batches. A full queue drops events
  (counted) instead of blocking, and nothing in it can raise, so **logging never slows or stops betting
  automation**. Uncaught exceptions (main thread and threads) are logged with their traceback.
- **When the database is away**, batches go to `data/logs/spool.jsonl` and are moved into the table on the next
  successful write (start.ps1 and stop.ps1 write their steps there too, before the API is up). Rotated above
  `logs.spool_max_mb`.
- **Secrets are masked before saving**: values of env/.env variables whose name looks secret
  (`logs.secret_env_pattern`: keys, the Stake access token, the database URL and its password), plus anything
  shaped like a Bearer token, `token=...` or a URL password (`logs.redact_patterns`). Tested.
- **What is recorded**: every automation step, every cycle, as its own event (success with a short summary and
  duration, or the error with traceback): `refresh`, `results`, `strategies`, `retrain`, `forward`, `patterns`,
  `edge_reality`, `scraper`, `log_retention`, and a `cycle` event; every Stake order and strategy bet status
  change (a session hook, wherever in the code it happens); Stake helper connects / errors / recoveries (from its
  heartbeat, and helper v0.1.7 reports failed price, bet-list, result and order requests itself:
  `POST /api/logs/helper`); collector requests that fail, hit the quota or have their key refused;
  football-data.co.uk files that fail; training / pattern / scrape run start, finish and failure.
- **Retention** runs from the automation loop every `logs.prune_every_hours`: info after `logs.keep_days` (14),
  everything after `logs.keep_error_days` (90), never more than `logs.max_rows`.
- **Logs page** (`/logs`, System section): health strip (last automation cycle, problems), errors per part
  (click to filter), last success / failure of each automation step, then the events with filters (level, part,
  time, text or regex, errors only); click an event for its details and traceback. **Open log window** starts
  salog in a console window on this PC (`POST /api/logs/open-window`).
- **salog** (`tools/salog/`, Rust): `.\salog.ps1` builds it on first use (needs Rust: `winget install
  Rustlang.Rustup`, installed on this laptop 2026-12-05) and runs it. Commands: `follow` (live; waits for the
  database and reconnects), `tail` (default), `errors` (with tracebacks), `summary` (API on/off, errors per
  part, each automation step's last success, stalled things: no cycle for `logs.stall_cycles` cycles, a run
  marked running whose process is gone, an approved order not sent after `logs.order_stuck_minutes`, the
  helper silent while Execution is on, events waiting in the spool), `show <id>`, `components`. Filters:
  `-l warning`, `-c stake,helper`, `--since 2h` / `--until`, `-g text` (`-r` for a regex), `--run`, `--order`,
  `--match`, `-n 100`, `--tb`, `--json`. Reads `.env` and `config/settings.toml` (+ your Settings-page changes);
  `cargo test` in `tools/salog` runs its tests.
- **Start-up** opens the log window at the end (`startup.open_log_window`, skipped if one is already open).
- To change: limits, levels, noisy-library levels and component names are all in `[logs]`.
- The Stake helper's own reports need helper **v0.1.7**: reload the extension once in `chrome://extensions`.
  Its heartbeat-based events (connects, errors) work with the old version too.

### Design context: PRODUCT.md (2026-12-06)
`PRODUCT.md` (repo root) records the product facts that dashboard design work must respect, for the Impeccable design
skill in `.claude/skills/impeccable/`. It covers the single owner on one laptop (no phone layout needed), their main
jobs (1. understand *why*: analysis, slip reasoning, models, patterns; 2. act on bets: approve, cash out, modes), plain
English kept on every page but quieter so the numbers come first, and honest reporting even when the models trail the
market.

### New dashboard look (2026-12-06)
Offered three design directions, the owner chose **"the category standard"**: a first-class dark analytics product
played straight, judged against **Stripe Dashboard** and **FotMob / Sofascore** (recorded in `PRODUCT.md`). What changed:
- **Always dark** (`<html class="dark">`), because the app is used in the evening. The colours live in one place:
  `frontend/src/index.css` re-tunes Tailwind's `zinc` scale (ground `#0b0b0d`, panels `#121215`, hairlines `#222228`)
  and adds one **indigo accent** (`bg-accent`, `text-accent`, `bg-accent-soft`) used only for the active page, selection,
  focus and primary buttons. Green, red and amber mean win/value, loss/error and waiting.
- **Inter** is self-hosted (`frontend/src/assets/fonts/`). Figures line up (`tabular-nums`) in right-aligned cells and
  anything with the `tabular` class. Not everywhere, because that widens Inter's hyphens.
- **Headline figures are joined strips:** wrap `<Stat>`s in `<Stats>` (`components/ui.tsx`). `<Stats bare>` goes inside a Card.
- **The plain-English guide is quieter:** a "What am I looking at?" button in each page header (`PageHeader` has a slot
  for it). It opens a right-hand panel on wide screens, or a panel under the header otherwise, and stays open across
  pages once opened (`components/Guide.tsx`, saved in the browser).
- Labels and table headers are sentence case, without small tracked capitals. Selected segments are `bg-zinc-700/80`,
  and primary buttons are `bg-accent text-accent-ink`.
- Money that can go up or down uses `<SignedRupees>` (`+₹1.10`, `−₹15.94` with a true minus, green or red). On/off
  switches turn indigo when on. Motion only answers a state change, except the step-by-step replay on Live analysis
  and Bet slips. No looping pulses; the only loops are "waiting" dots and run spinners while work is running.
- **The design system is written down in `DESIGN.md`** (named "The Evening Ledger": tokens, type sizes, components,
  do's and don'ts), with a machine-readable copy in `.impeccable/design.json`. Read it before restyling anything. The
  direction contract is `.impeccable/surfaces/frontend-src-app-tsx.md`.
- Checked by an independent design review (the five main pages at 1536×864, `.impeccable/review/*.png`). Every
  scored fix is done. **Open decision for the owner:** a picks table with one-click Approve on the Overview (offered,
  not built). Known leftovers that don't show: light-mode classes such as `bg-white` remain next to their `dark:`
  versions, and are harmless because the app is always dark. A few counts use 9–10 px text.

### ML model review: docs/ml-model-review.md (2026-12-06)
A read-only review of every model and correction layer (usage, accuracy, data, standards); nothing in the app was
changed. **None of its fixes is built yet.** Headlines: the foundations meet standard practice (odds firewall,
point-in-time inputs, season-by-season testing, honest scoring). The ensemble is well calibrated in the backtest but
behind the bookmakers by 0.0147 log loss on 1X2 [0.0128, 0.0167] and 0.0066 on O/U, in all ten leagues; most of
that gap already exists against prices from days before kick-off. Findings to fix first:
1. `players` inputs use the real XI in training and a guessed XI live ("regulars not starting" averages 3.27 in
   played matches, 0.24 in upcoming ones); the group is on in the live models.
2. The selected-pick correction is active on a count of picks alone; its cross-validated check currently says it
   makes chances worse (0.5954 → 0.5989).
3. Input-group selection acts on noise: changing only XGBoost's random seed moves the score by 0.0003–0.0008, the
   size of the bar. Only `af_stats` is a proven gain (+0.001), and it comes from API-Football (Pro ends 2027-01-04).
4. Final models never fit the newest 15% of matches (after 2025-03-29); a refit measured about +0.001.
Also: the temperature correction activates at 200 matches with an interval of [0.84, 1.80]; the neural net stops
at epoch 2; `nn_auto` is worse than `nn`; the stored `xgb` backtest is 203 rows short (cause found and fixed on 2026-12-25).

### Next steps (in order)
0. **Owner's decision (2026-12-04): Compounder (strategy 2) stays on Auto**, with Execution ON, even though the
   edge reality check shows no edge level has made money in the backtest (its bets are ₹1 test bets within the
   `.env` caps). Don't switch it to paper or add an edge-band gate unless the owner asks; `edge_reality.lookup` /
   `any_profitable` are ready if they do.
   **2026-12-19:** the owner asked for value on every slip leg (`strategies.simple.min_leg_value`, see "Value on
   every slip leg"); Compounder stays on Auto. **2026-12-25:** the owner asked for bets again, so value by the
   model's own chance is enough when nothing else fits ("Bets on most match days again").
0. **The Odds API** collects prices (see its section above; switched on on the Data sources page). After the next
   matchday, read the **closing-line value** card on the Results page: it is the quickest honest test of whether
   picks beat the market. Watch the credits on the Data sources page (500 a month on the free plan).
0. **Must every model agree?** Off for real slips since 2026-12-25 ("Bets on most match days again"). Read the card on the
   Performance report once a few hundred disputed picks have settled: clearly worse than the agreed ones = switch the
   rule on again (`strategies.simple.real_max_disagreement = 0.10`).
0. **Which value did the picks have?** Once a few hundred picks with value only by the model's own chance have settled, read
   that card on the Performance report: clearly worse at the close than the others = switch `own_value_step` off.
0. **Pick correction on the picks that pass: tested on 2026-12-24, no fix works** (see
   "Can the pick correction be made honest on the picks that pass?"). It needs better models, not another correction.
   Measure it again when a retrain clearly improves the back-test.
0. **Both teams score has only 14 value legs of its own to learn from** (2026-12-24), and few new ones will come now that
   its picks rarely pass. The forward test could make mock value picks there at Stake's stored prices, as it does for 1X2
   and over/under, so the correction gets real evidence without betting.
1. Nothing to do by hand: the weekly retrain re-tests players, injuries, team stats, European games and (new)
   player ratings and coach as their data grows (lineups now 27k matches). **Once the API-Football back-fill is done (about a day), start a
   training run with auto-selection** so the new groups and the full xG history are tested straight away. This now
   happens by itself: `training.retrain_after_new_details` starts a run once the newest seasons' match details are
   all in (`backend/automation.py`, `backfill_finished_since`).
1. **Before 2027-01-04** (Pro ends): **the owner decided on 2026-12-04 not to renew.** So API-Football is not
   made the only source (the owner had asked about dropping the others to end team-name collisions): until then,
   use Pro to back-fill history with API-Football IDs mapped to ours; afterwards ESPN, football-data.org,
   OpenLigaDB and football-data.co.uk keep the current season coming. The collector drops to the free plan by
   itself after Pro (see Known issues). Optional while Pro lasts: fetch **confirmed lineups** about 50 minutes before
   kickoff (`fixtures?ids=` for upcoming matches) and re-predict with the real XI.
1. **ClubElo (2026-12-15): switched off.** ClubElo retired api.clubelo.com (it never answered this app) and its new site has no data download or method page. The Data sources card had said "last success 3 min ago": that was the last attempt; it now shows the last request that worked. If the API comes back: switch it on, then check its method page for odds.
   (Old note:) retry api.clubelo.com; once it answers, check its method page for odds. If it uses results only,
   set `collector.providers.clubelo.verified_odds_free = true`, check `unmatched_clubs()`, and A/B test the group.
1. **Patterns page:** check after each weekly retrain whether anything gets confirmed and whether Over/Under 2.5
   crosses the adoption bar. Optional next upgrades: hyper-parameter search (Optuna) inside the weekly retrain, and
   per-league corrector intercepts. The pattern runs only see `ml_ensemble`; set `patterns.model` to check another.
1. Watch the **Results** page: once a few hundred more legs settle, check that the corrected chance tracks the hit
   rate per model and market (cross-validated row "All"), and which leagues and price ranges lose. If the correction
   keeps cutting almost every candidate, that is the evidence saying the models are not yet beating the price there.
2. First real cash-out through the dashboard (owner's click) and first strategy multi in approve mode, to confirm end to end.
2. Compare the ML models with Elo/Dixon-Coles and the market on the Models page; tune them (hyper-parameter search,
   calibration layer) and paper-trade the best one.
3. **Cross-league strength:** add European competitions and domestic cups to the ESPN spider; **one global model
   with league-level strength offsets** (hierarchical), optionally fine-tuned per league. Not fully separate
   per-league models, because teams from different leagues meet.
4. **Player layer** (when the backfill completes): player pages; regularised adjusted plus-minus (impact per 90,
   attack and defence); lineup-adjusted team strength; **best-XI search** over the current squad; **transfer
   what-if** (add a player's impact rating to the expected XI and re-predict); player vs opponent style; then the
   **3D style maps**.
5. **Parsers for the collected API data** (OpenLigaDB goal minutes; API-Football's are done) and
   **injury/news spiders** (Scrapy) feeding availability features; then retrain from the Training page.
6. Retrain, backtest, paper-trade; compare with the market; only then consider Auto mode with real money.

### Tools and stack
Python 3.12 (`.venv`), FastAPI + uvicorn, SQLAlchemy 2 (async with asyncpg; psycopg for Scrapy), Alembic, PostgreSQL 17 in Docker, pandas/numpy/scipy/scikit-learn, **XGBoost 3.4 (CUDA) and PyTorch 2.15 (CUDA 13.2)**, Scrapy, httpx/aiohttp; React 19 + Vite + TypeScript + Tailwind v4 + TanStack Query + lucide icons; a Chrome MV3 extension; pytest + ruff. GitHub: `nirvaannair/SportsAnalyzer` (work happens on branch `claude/football-betting-ml-analyzer-e7dd8d` and is merged through PRs; `gh` is at `C:\Program Files\GitHub CLI\gh.exe`, not on PATH).

### Day-to-day: what must be running
`Start SportsAnalyzer.cmd` (desktop shortcut **SportsAnalyzer**) does steps 1–3; see the Easy guide at the top. By hand:
1. **Docker Desktop** (database container `sportsanalyzer-db`).
2. **API:** `.\.venv\Scripts\uvicorn.exe backend.api.main:app --reload --port 8000`
3. **Dashboard:** `npm --prefix frontend run dev`, then open http://localhost:5173
4. For Stake: Chrome with the **SportsAnalyzer Stake Helper** extension loaded from `extension/` and a logged-in stake.com tab.

### Dashboard pages
Live analysis (animated walk-through of the analysis of every Stake-linked match, incl. the patterns that apply) · Bet slips (how each strategy narrows Stake down to its slip, why each leg, why not the near-misses, slips made) · Patterns (what the pattern finder found, confirmed and adopted, with the held-out numbers) · Players (impact ratings, squads, best XI) · Team news (7-day mood, scored headlines, injuries) · Training (start/stop runs, live loss curve per season fold, global-vs-league table, backtest scores, which data helped per market) · Data sources (collector switches, budgets, quota meters, queue) · What API-Football has collected (`/sources/api-football`: league × season coverage, identity checks) · Logs (every event from every part, health strip, filters, open the log window) · Overview (top row: live Stake balance, money on Stake now with payout if all win, bets sent by the system today versus caps, strategies on; System card: helper, execution, learned requests, automation, predictions, scraper; In-play payout card; strategy controls: on/off, paper/approve/auto, reinvest %, settings incl. confidence band and multi legs) · Bet ledger (each leg's result) · Results (legs won/lost by model, strategy, market, league, price; the selected-pick correction) · Matches (model probabilities vs prices) · Stake (helper, balance, switches, learned requests, approvals, Your Stake bets + cash-out, outcomes) · Models (backtest metrics, calibration, simulated bets) · Data sources · Scraper (runs, live log, items) · Identity review. Pages marked P2–P4 in the sidebar are not built yet.

---

## Running it locally (Windows, PowerShell)

One-time setup:

```powershell
copy .env.example .env          # then fill in keys and a POSTGRES_PASSWORD
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
npm --prefix frontend install
```

Every time (one terminal each for the API and the dashboard):

```powershell
docker compose up -d --wait db                                    # Postgres 17 on localhost:5433
.\.venv\Scripts\alembic.exe upgrade heads                         # apply database migrations (all branches)
.\.venv\Scripts\uvicorn.exe backend.api.main:app --reload --port 8000   # API on :8000
npm --prefix frontend run dev                                     # dashboard on http://localhost:5173
```

Data (safe to re-run; unchanged files are skipped):

```powershell
.\.venv\Scripts\python -m backend.cli import-fdcuk                      # results + odds, 2015/16 to now (~25 min first time)
.\.venv\Scripts\python -m backend.cli import-fdcuk --from 2026          # just refresh the current season
.\.venv\Scripts\python -m backend.cli sync-api-football --season 2023   # 10 API-Football requests, then team matching
.\.venv\Scripts\python -m backend.cli import-fixtures                   # upcoming matches (next few days); run daily
.\.venv\Scripts\python -m backend.cli backtest                          # walk-forward test of all models (~5 min)
.\.venv\Scripts\python -m backend.cli predict                           # predict upcoming matches
.\.venv\Scripts\python -m backend.cli resolve-teams                     # re-run team matching
.\.venv\Scripts\python -m backend.cli summary                           # what is in the database
```

Checks:

```powershell
.\.venv\Scripts\python scripts\run_tests.py  # every test, in parts at the same time (about 30 s)
.\.venv\Scripts\python -m pytest -q      # the same in one go (DB tests skip if Postgres is down)
.\.venv\Scripts\ruff.exe check .         # lint
npm --prefix frontend run build          # type-check + build the dashboard
```

| Path | What lives there |
|---|---|
| `backend/api/` | FastAPI app the dashboard calls |
| `backend/cli.py` | Command line for imports and maintenance |
| `backend/core/leagues.py` | The 10 tracked leagues and each provider's league ID |
| `backend/ingestion/` | Importers: football-data.co.uk, API-Football |
| `backend/models/` | Prediction models (Elo, Dixon-Coles, blend) and walk-forward backtest. **Never sees odds** |
| `backend/evaluation/` | Scoring on real results; the only code that reads prices (as payouts) |
| `backend/integrations/` | Provider adapters, rate limiter, raw payload storage |
| `backend/identity/` | Name normalization and team matching across providers |
| `backend/database/`, `alembic/` | SQLAlchemy models and migrations |
| `frontend/` | React + Vite + Tailwind dashboard |
| `tests/` | pytest suite |

### Stake browser helper

Stake's betting API sits behind Cloudflare, which only lets real browsers through, so bets are
placed from **your own logged-in Stake tab** by a small Chrome extension in `extension/`
(install steps in `extension/README.md`). The dashboard's **Stake** page has the switches
(Learn mode, Execution; both off by default) and the approval queue. The app enforces the
limits in `.env` (`STAKE_MAX_BET`, `STAKE_TEST_BUDGET`, `STAKE_MAX_BETS_PER_DAY`, each optional) before any
bet is handed to the helper. From v0.1.8 the helper updates itself when the folder has a newer version (it reloads
the extension and its Stake tab); an older helper needs one reload in `chrome://extensions`.

### Data notes

- **football-data.co.uk is the seed source.** It defines the canonical teams and matches; every other provider's teams are matched to them (by shared results first, names second). Anything uncertain goes to the dashboard's Identity review page.
- **Closing-odds coverage:** 2015/16–2018/19 have Pinnacle closing odds only; 2019/20–2024/25 have Pinnacle, Bet365 and the market average; **Pinnacle stops partway through 2025/26**. From then on, models are judged against the market-average closing price.

---

## 1. What you asked for, restated

| # | Requirement | How I read it |
|---|---|---|
| 1 | Sports analyzer, football first | The core is football-specific, but provider, identity and betting layers stay sport-agnostic so other sports can be added later. |
| 2 | Data from many API providers, **free plans only** | API-Football, TheSportsDB, football-data.org, and similar. Slow ingestion is fine: the system can spend days backfilling within daily quotas. |
| 3 | Providers use different structures and IDs | Every provider's raw response is stored as-is, then mapped onto one **canonical** set of teams, players, competitions and matches through an identity-resolution layer. |
| 4 | Scrape news for injuries to star and key players | Scheduled scrapers read news and injury pages, extract (player, status, expected return), link the player to the canonical player, and turn it into model features. |
| 5 | "Crazy" ML analysis with whatever maths is best | A layered model stack: team-strength ratings, a goals model, gradient-boosted models on rich features, calibration, and an ensemble. Details in §5. |
| 6 | Bets created and placed on Stake via "the StakeAPI" | An execution layer that turns model output into bet slips and submits them to Stake. **There are big caveats here; see §7.** |
| 7 | Monitor every bet | A full bet ledger: every proposed, placed, settled, void or failed bet, with the model's reasoning, the odds taken, the closing odds and the P&L. |
| 8 | Strategic betting, e.g. auto-compounding | A strategy engine: compounding, fractional Kelly, flat stakes and ladders, with bankroll rules and kill switches. |
| 9 | Nice dashboard, polished, clean, minimal | A local web app (FastAPI backend + React frontend) with a restrained, minimal design. |
| 10 | Runs locally | Everything runs on your machine: Postgres, the backend API, a background worker/scheduler and the frontend. Nothing is hosted. |

---

## 2. What is already in the repo

See **Project handover → Status** at the top; it is kept current.

---

## 3. Target architecture

```
┌──────────────────────────────────────────────────────────────────────────┐
│                         Local machine (Windows)                          │
│                                                                          │
│  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐                  │
│  │ API adapters │   │ News scrapers│   │ Odds sources │  ← scheduler     │
│  │ (free tiers) │   │ (injuries)   │   │ (Stake + API)│    (worker)      │
│  └──────┬───────┘   └──────┬───────┘   └──────┬───────┘                  │
│         ▼                  ▼                  ▼                          │
│  ┌────────────────────────────────────────────────────┐                  │
│  │ 1. RAW layer      raw_provider_observations (done) │                  │
│  ├────────────────────────────────────────────────────┤                  │
│  │ 2. PARSED layer   provider_* tables (per provider) │                  │
│  ├────────────────────────────────────────────────────┤                  │
│  │ 3. IDENTITY       canonical_* + provider mappings  │ ← review queue   │
│  ├────────────────────────────────────────────────────┤                  │
│  │ 4. CANONICAL      matches, teams, players, events, │                  │
│  │                   lineups, injuries, odds history  │                  │
│  └───────────────────────┬────────────────────────────┘                  │
│                          ▼                                               │
│  ┌────────────────────────────────────────────────────┐                  │
│  │ 5. FEATURES   point-in-time feature store          │                  │
│  │ 6. MODELS     ratings → goals model → GBM → ensemble│                 │
│  │ 7. PRICING    probabilities → fair odds → value     │                 │
│  └───────────────────────┬────────────────────────────┘                  │
│                          ▼                                               │
│  ┌────────────────────────────────────────────────────┐                  │
│  │ 8. STRATEGY   staking + compounding + risk limits  │                  │
│  │ 9. EXECUTION  paper broker │ Stake broker          │                  │
│  │ 10. LEDGER    bets, settlements, bankroll history  │                  │
│  └───────────────────────┬────────────────────────────┘                  │
│                          ▼                                               │
│     FastAPI (REST + WebSocket) ───────► React dashboard (localhost)      │
│     PostgreSQL                                                           │
└──────────────────────────────────────────────────────────────────────────┘
```

### Proposed stack

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Already in use; best ML ecosystem. |
| DB | PostgreSQL (already set up) + Alembic | JSONB for raw payloads, solid for time series of odds. |
| Backend API | FastAPI | Async, matches the existing async SQLAlchemy code. |
| Scheduler / worker | APScheduler in a separate worker process, jobs persisted in Postgres | No Redis needed; runs ingestion, scraping, model runs and bet settlement. |
| HTTP | `httpx` (async) | Already a natural fit for the adapters. |
| Scraping | `httpx` + `selectolax`/BeautifulSoup; Playwright only where JS rendering is needed | Lightweight first, a headless browser only as a fallback. |
| ML | `numpy`, `scipy`, `pandas`/`polars`, `scikit-learn`, `LightGBM`, `statsmodels`, optionally `PyMC` | See §5. |
| Experiment tracking | MLflow (local file store) | Compare model versions and keep artifacts. |
| Frontend | React + Vite + TypeScript, Tailwind, shadcn/ui, Recharts/visx, TanStack Query | Clean, minimal, fast to build and polish. |
| Packaging | `pyproject.toml` + a standard `.venv`; Postgres in Docker Compose | Easy local setup on Windows. |

---

## 4. Data ingestion

### 4.1 Free data sources (planned)

Free-tier limits change often. Each adapter reads the real limits from response headers or config instead of hard-coding them.

| Source | Type | Used for | Notes |
|---|---|---|---|
| **API-Football** (api-sports.io) | API, free key | Fixtures, results, lineups, events, player stats, injuries, some odds | Adapter already built. The free plan has a small daily request cap and restricted seasons, so backfill is slow but steady. |
| **football-data.org** | API, free key | Fixtures, results, standings, squads for top competitions | Per-minute limit and a limited competition list on the free tier. |
| **TheSportsDB** | API, free/test key | Team and player metadata, badges, venues, some events | Good for metadata and images; thinner on stats. |
| **football-data.co.uk** | Free CSV downloads | **Decades of results with bookmaker closing odds** | The most valuable source for ML: it gives the historical market prices needed for backtesting. No key needed. |
| **OpenLigaDB** | Free API | German leagues | No key needed. |
| **The Odds API** | API, free credits | Current odds from many bookmakers | Small monthly credit allowance, so use it sparingly. |
| **Understat / similar xG sites** | Scrape | Shot-level xG for the top leagues | Only within each site's terms and robots.txt, cached heavily. |
| **Stake** | Unofficial GraphQL | The odds you actually bet at; your balance and bet history | See §7. |

### 4.2 Ingestion principles

1. **Raw first, always.** Every response goes into `raw_provider_observations` (already built). Parsing can be re-run at any time without spending quota again.
2. **A quota-aware planner.** A job queue ranks work by value (upcoming fixtures > recent results > deep history) and spends each provider's daily budget across it. Backfilling full history over days or weeks is expected and fine.
3. **Incremental sync.** Separate cadences for upcoming fixtures, live and just-finished matches, odds snapshots, news and deep history (the `*_INTERVAL_SECONDS` settings already exist).
4. **Point-in-time correctness.** Every record keeps `received_at`, so models only ever train on what was knowable *before* kickoff. Without this, backtests are worthless.

### 4.3 Identity resolution (different IDs per provider)

This is the part that makes multi-provider work possible. The domain model is already in `backend/identity/`; what's left is persistence and a resolver.

- **Tables:** `canonical_teams`, `canonical_players`, `canonical_competitions`, `canonical_seasons`, `canonical_matches`, `provider_entity_mappings` (provider, entity type, provider ID → canonical ID, status, method, confidence, evidence) and `identity_conflicts`.
- **Resolution cascade** (the order follows the existing `ResolutionMethod` enum):
  1. Exact external identifiers, and cross-references a provider exposes (for example a provider that also lists another provider's ID).
  2. Deterministic rules (same competition + season + normalized name).
  3. Name and context: a team matches on normalized name + country + competition; a player on name + date of birth + nationality + current team; a match on date ± 1 day + both resolved teams.
  4. Fuzzy and composite scoring (token-set similarity, Jaro-Winkler, transliteration-aware normalization, alias lists such as "Man Utd" / "Manchester United FC").
  5. Anything below the confidence threshold (0.95 by default) goes to a **review queue in the dashboard**, where you approve, reject or merge with one click. That becomes a `MANUAL_OVERRIDE`, and the system learns the alias.
- **Matches anchor everything.** Once two providers' fixtures resolve to the same canonical match, their team and player IDs from that match become strong evidence for each other.

### 4.4 Injury and news scraping

- **Sources:** injury tables and team-news pages from major outlets, club official sites, league injury reports, and Reddit's API for fast-moving team news. Every scraper respects robots.txt and site terms, identifies itself honestly, caches aggressively and runs at low frequency.
- **Pipeline:**
  1. Fetch → store raw HTML/JSON in the raw layer (same table, `payload_format = html`).
  2. Extract article text and publish time.
  3. **Entity linking:** find player and team names and resolve them through the identity layer.
  4. **Status classification:** `out`, `doubtful`, `returning`, `suspended`, `fit`, plus an expected-return date and injury type. Start with rules and keyword patterns, then upgrade to a small fine-tuned classifier (or, optionally, an LLM call per article for higher accuracy).
  5. Combine with structured injury data from API-Football and de-duplicate across sources, weighting each source by its reliability.
- **"Star or key player" is computed, not hand-labelled.** Player importance comes from minutes share, xG/xA contribution, rating, and the team's results with versus without the player. A missing striker who scores 40% of the team's goals moves the model far more than a missing backup full-back.

---

## 5. The ML and maths stack

"Crazy" here means *rigorous and layered*, not just big. Football outcomes are low-scoring and noisy, so the models combine solid statistical structure with careful player-level feature engineering.

### 5.0 The core rule: the model never learns from bookmaker odds

Odds are shaped by bookmaker margins and by where the public puts its money (popular clubs, favourites, recent headlines). So **SportsAnalyzer forms its own opinion from football data only**:

| Odds are **never** used for | Odds **are** used for |
|---|---|
| Model inputs (no odds, odds movement or implied probabilities as features) | The **price** of a bet: after the model has fixed its probability, the price decides whether the payout is worth it |
| Blending or "shrinking" the model towards the market | **Stake size** (Kelly needs the payout) |
| Deciding which matches look interesting | Reporting, e.g. a "market disagrees" diagnostic shown on the dashboard, never fed back into decisions |

Why the price still matters: if the model gives a team a 50% chance, odds of 2.50 pay more than that risk is worth (a good bet) and odds of 1.60 pay less (a bad bet), even though the prediction is identical. Ignoring the price entirely would mean taking bad prices and losing to the bookmaker's margin.

This is enforced in code: a test fails if any odds-derived column reaches a model's feature set. Without the market as a safety net, the model has to be well calibrated on its own, so bets also need a minimum edge **and** low model uncertainty (§5.5).

### 5.1 Layer 1: team-strength ratings
- **Elo / pi-ratings** with home advantage and margin of victory, updated match by match.
- **Dynamic attack and defence strengths**: a time-decayed Dixon-Coles style model, refitted regularly.
- **xG-based ratings** where xG data exists (more stable than goals); shots and shots-on-target ratings for the second tiers, where xG is not available.

### 5.2 Layer 2: goals model (the core probabilistic engine)
- **Dixon-Coles (bivariate Poisson with low-score correction)** with exponential time decay. It produces a full score-line probability matrix, from which all markets follow: 1X2, over/under, BTTS, correct score.
- A **Bayesian hierarchical version** (PyMC) for proper uncertainty, which helps a lot for promoted teams and second tiers, and feeds the "low uncertainty" requirement for betting.

### 5.3 Layer 3: the player layer
How a team plays **with and without** each player, and how players perform against the kind of opponent they face next.

**Data (free, collected over days within quotas):**
- **Understat** (top-5 first divisions, 2014/15 on): per-match lineups, minutes, xG, xA, shots and key passes for every player. Scraped slowly, cached, within the site's terms.
- **API-Football** (all 10 leagues): lineups, substitutions, per-player match stats and ratings, injuries and suspensions. One request per fixture, so a quota-aware queue backfills about 90 fixtures a day; a full league-season takes about 4 days. The free plan's season limits apply.
- Injury and team news from the Phase 2 scrapers.

**Models:**
- **Player impact (with/without):** each match is split into segments between substitutions and red cards. A regularised regression (ridge / Bayesian *adjusted plus-minus*) learns each player's effect on the team's xG for and against per 90 minutes, controlling for teammates and opponents. Priors come from position and previous seasons, so new or rarely used players don't produce wild numbers.
- **Lineup-adjusted strength:** a team's rating for a match is built from its **expected XI**. When a key player is injured, the team's attack or defence rating drops by that player's measured impact, not by a guess.
- **Player vs opponent:** a player meets a specific club only about twice a season, which is far too little data to trust. So performance is modelled against **opponent style types** (below), shrunk towards the player's overall level: "how does this striker do against deep, low-block defences?"

### 5.4 Layer 4: 3D team style maps
- Every team-season, and a rolling recent-form window, becomes a **style vector**: tempo, shot volume and quality, xG for and against, set-piece share, directness, defensive line and pressing proxies, home/away splits.
- These are reduced to **3 dimensions** (PCA, then UMAP) and clustered into **style types**.
- The dashboard shows an interactive **3D map**: one point per team, trails showing how a team's style moved across seasons, colour by cluster, click a team for its page.
- The clusters are also model inputs: team-vs-style results and player-vs-style performance (Layer 3).

### 5.5 Layer 5: gradient boosting, calibration and the betting decision
- **LightGBM** on point-in-time features: layer 1–4 outputs, form, availability (lineup-adjusted strength, missing-player impact), schedule (rest days, congestion, travel, European midweek games) and context (table position, motivation, derby, manager change). **No odds.**
- **Calibrate** with isotonic regression on out-of-sample predictions. Value betting needs calibrated probabilities, not just accuracy.
- **Bet only when** `edge = p_model × price − 1` exceeds a threshold **and** the Bayesian uncertainty interval for p_model also clears it. The price is Stake's at the moment of betting.

### 5.6 Validation (the part that decides whether any of this is real)
- **Walk-forward backtesting** by season and matchweek, using only information available before kickoff.
- **Primary metrics, judged on real results:** log loss, Brier score, ranked probability score, calibration curves, and **ROI at the prices actually available**.
- **Betting rules** are judged by what their bets were worth at the closing price, its margin removed (since 2026-12-25): it shows in dozens of bets what wins and losses show in thousands. The models are never tuned on it: they learn from results only.
- A model is **promoted to live betting** only after positive, well-calibrated paper-trading results over a meaningful sample.

> Honest expectation: beating bookmakers is hard, and a model that ignores the market must be well calibrated on its own. Edges, if they exist, tend to sit in **second tiers, team news not yet priced in (injuries, lineups), and totals/BTTS**. The system is built to find out where you have an edge, and to show you clearly when you don't.

---

## 6. Strategy engine and compounding

Strategies are configurable objects in the dashboard. Each one owns a bankroll and has its own rules.

| Strategy | Behaviour |
|---|---|
| **Flat** | A fixed stake or fixed % of bankroll per bet. |
| **Fractional Kelly** | Stake = f × Kelly(p, odds), with f usually 0.1–0.33. Kelly on overconfident probabilities ruins bankrolls, so it is always fractional and capped. |
| **Auto-compounding (bankroll %)** | Each new stake is a % of the *current* strategy bankroll, so wins grow future stakes automatically and losses shrink them. |
| **Compounding ladder (rollover)** | The return of bet *n* becomes the stake of bet *n+1*, for up to *k* steps, then the profit is banked and the ladder restarts. This is your "winnings of one bet go to the next" mechanism. |
| **Accumulator builder** | Combine independent value selections (no correlated legs from the same match unless modelled). |

**Risk controls on every strategy (required, not optional):**
- Max stake per bet, per day and per match; minimum edge; minimum and maximum odds.
- A **max-drawdown kill switch**: the strategy pauses itself after an X% drop from its peak.
- A daily loss limit and a cooldown after a losing streak.
- **Profit lock:** bank a % of profits out of the compounding pot.
- A global kill switch in the dashboard header that stops all execution immediately.
- **Execution modes per strategy:** `paper` (simulated, the default) → `approve` (each bet waits for one click from you) → `auto` (fully automatic).

The ladder's risk grows exponentially: a 5-step ladder at odds of 2.0 needs five wins in a row, and its stakes double every step. The dashboard shows the probability of completing the ladder and the expected value before you enable it.

---

### 6.1 Controls on the Overview page (agreed 2026-11-25)

- **Active strategies:** pick which strategies run (flat, fractional Kelly, compounding %, ladder…), each with its own bankroll.
- **Reinvest % of winnings:** of every winning bet's profit, X% goes back into the compounding pot and the rest is banked (locked profit). 0% = flat staking, 100% = full compounding.
- **Mode per strategy:** `paper` → `approve` (you click each bet) → `auto` (bets go straight to Stake through the helper, no click).
- **Auto mode is still bounded** by per-bet cap, daily cap, bankroll %, drawdown kill switch and the global Execution switch. It is switched on by you, after paper trading shows calibrated, profitable results.

## 7. Stake integration: important findings

I read the `StakeAPI` package in your main checkout (`chipadevteam/StakeAPI`). Here is what it actually does:

1. **It is unofficial.** Stake does not publish a public betting API. The package works by replaying the browser's own GraphQL calls (`/_api/graphql`) with an `x-access-token` copied from DevTools.
2. **Only the balance query is real.** `get_user_balance()` sends a real GraphQL query (`UserBalances`). Everything else, including `place_bet()`, `get_sports_events()` and `get_bet_history()`, calls REST paths like `/api/v1/bets/place` that look invented and that Stake almost certainly doesn't serve. **As it stands, the package cannot place a sports bet.**
3. **Placing sports bets would mean reverse-engineering Stake's own sportsbook GraphQL operations** (fetching fixtures and markets, then the bet mutation) from the browser's network traffic, and keeping up when Stake changes them. It is doable but fragile. It also sits behind Cloudflare, so requests need the right headers and sometimes break.
4. **Account risk.** Automated betting with a scraped session token very likely breaks Stake's terms of service. Stake can restrict or close accounts and hold balances, and it limits accounts that win consistently. Stake.com is also not legally available in many countries. **You need to confirm that you can legally use Stake where you live and that you accept this account risk.**

### 7.1 What the StakeAPI docs add (checked 2026-11-25)

I read the documentation you pointed to (the hosted site at chipadevteam.github.io/StakeAPI and the full `docs/` folder in the repo):

- **Placing a bet:** the betting guide only shows `client.place_bet({"game_id": ..., "amount": ..., "currency": "btc", "bet_type": "single"})`. That calls the same invented REST path (`/api/v1/bets/place`) and uses a casino-style payload. **There is no sportsbook bet mutation anywhere in the docs or the code.**
- **Sports data:** a `SportsEvents` GraphQL query (`sportsEvents(first, sportSlug) → markets → outcomes { name odds }`) exists in `endpoints.py`. Its shape looks guessed rather than captured from real traffic; it needs to be checked against a live response.
- **Bet history:** a `BetHistory` query on `user.bets` exists. It selects `game { name slug }`, which suggests casino bets, so sportsbook bets may need different fields.
- **Rate limits:** the docs only cover the client's own throttling (`rate_limit=…`) and a `RateLimitError`. Stake's real limits are not documented.
- The docs actively promote betting bots. They say nothing about Stake's terms of service, so the account risk above still applies.

**Conclusion:** the docs don't change the plan. The working pieces are the token-based GraphQL transport and the balance query. Fixtures, odds and bet placement have to come from **real requests captured from your browser.**

**What you will do once (before Phase 6):** on stake.com, open DevTools → Network, filter for `graphql`, then:
1. open a football match page (captures the fixture/markets/odds query),
2. add a selection to the bet slip and place one minimum-stake INR bet (captures the bet mutation and its variables: outcome IDs, amount, currency, odds-change setting),
3. open My Bets → sports (captures the sports bet history query).

Then save each request body (**not** the headers or token) into `backend/execution/stake/operations/*.graphql`. I'll build `StakeBroker` on those exact operations and verify them read-only first.

**How I plan to build it so the rest of the system doesn't depend on it:**
- An abstract `Broker` interface with `get_balance`, `get_markets`, `quote`, `place_bet`, `get_open_bets` and `get_settled_bets`.
- `PaperBroker`: a full simulation using real odds snapshots. It is the default and is used for all validation.
- `StakeBroker`: my own small GraphQL client (I won't build on the package's invented REST endpoints), with read-only operations first (balance, markets/odds, bet history), and bet placement added only after it is verified manually against your account, in small stakes, in `approve` mode.
- **Idempotency:** each bet has a client-side key, so a retry can never place it twice. The ledger is reconciled against Stake's bet history.
- **Odds-change guard:** re-quote right before placing and reject the bet if the price dropped below the edge threshold.
- **Token handling:** the token is stored only in the local `.env` (git-ignored), never logged, and the dashboard shows when it has expired and needs replacing.

---

## 8. Dashboard

Minimal and calm: a neutral palette, one accent colour, generous whitespace, a dense data table only where it earns its place, light and dark modes.

| Page | Contents |
|---|---|
| **Overview** | Bankroll curve, today's P&L, open exposure, ROI/yield/CLV tiles, active strategies, global kill switch. |
| **Fixtures** | Upcoming matches in the 10 phase-1 leagues with model probabilities vs market, fair odds, edge, injury flags, and drill-down into the score matrix and feature contributions. |
| **Value bets** | The current opportunities ranked by edge × confidence, with approve/reject for `approve`-mode strategies. |
| **Bet ledger** | Every bet: status, stake, odds taken vs closing odds, P&L, strategy, model version and a "why" panel. Filterable and exportable. |
| **Strategies** | Create and edit strategies (type, bankroll, limits, mode), with a compounding simulator (Monte Carlo of bankroll paths) before enabling. |
| **Models** | Backtest results, calibration plots, log loss and ROI over time (CLV as a side diagnostic), model version comparison, promote/demote. |
| **Team news** | The injury and suspension feed with source, confidence and estimated impact on the next match. |
| **Data sources** | Provider health, quota used/remaining today, backfill progress, last sync, errors. |
| **Identity review** | Unresolved and conflicting provider-to-canonical mappings, with approve/merge/reject. |
| **Settings** | API keys (masked), Stake token status, schedules, thresholds. |

Live updates (new odds, bet placed, bet settled) arrive over a WebSocket.

---

## 9. Build roadmap

| Phase | Deliverable |
|---|---|
| **0. Foundations** | `pyproject.toml` + `.venv`, pytest suite, remove the broken `StakeAPI` gitlink (our own `StakeBroker` replaces it), `.env.example`, `docker-compose.yml` for Postgres, lint/test scripts. |
| **1. Data** | Parsed and canonical tables; identity resolver + review queue; adapters for football-data.org, TheSportsDB and the football-data.co.uk CSV importer; quota-aware backfill planner. |
| **2. News** | Injury scrapers, entity linking, status classification, player-importance metric. |
| **3. Models** | Feature store; Elo + Dixon-Coles; LightGBM; calibration; walk-forward backtester with historical odds; MLflow. |
| **4. Strategy + paper trading** | Strategy engine, risk controls, `PaperBroker`, ledger, settlement job. |
| **5. Dashboard** | FastAPI endpoints + React UI for every page in §8. |
| **6. Stake** | Read-only `StakeBroker` → `approve`-mode placement → `auto` mode only after positive, well-calibrated paper-trading results. |

---

## 10. Decisions (agreed 2026-11-25)

| Topic | Decision |
|---|---|
| Bookmaker | **Stake**, using your **INR wallet**. All amounts, limits and P&L are stored and shown in INR. |
| Leagues (phase 1) | **Top 5 + second tiers:** Premier League, Championship, La Liga, Segunda División, Serie A, Serie B, Bundesliga, 2. Bundesliga, Ligue 1, Ligue 2. |
| Markets | **1X2, Over/Under goals, BTTS.** All three are derived from the Dixon-Coles score matrix, plus the GBM layer. Asian handicap is out of scope for now. |
| Automation | **Paper → approve → auto.** Each strategy starts in paper mode. Approve mode unlocks once the Stake broker is verified. Auto mode unlocks only after positive, well-calibrated paper-trading results over a minimum sample. **Models never use bookmaker odds as inputs** (§5.0). |
| Default risk limits | **Conservative:** max 2% of strategy bankroll per bet, 0.25× Kelly, auto-pause at 20% drawdown from peak. Each strategy can override these in the dashboard. Hard caps stay in config. |
| Frontend | **React + Vite + TypeScript + Tailwind**, shadcn/ui, Recharts, TanStack Query. |
| Database | **PostgreSQL via Docker Compose** (`docker compose up -d db`), migrated with Alembic. |

### Still needed from you

1. **API keys in `.env`** (never in chat): API-Football (you have it), football-data.org (free sign-up), and The Odds API (optional). TheSportsDB's free test key is used unless you have your own.
2. **Captured Stake sportsbook requests** before Phase 6 (see §7.1). Not needed until then.

---

## 11. Disclaimer

This is a personal research tool. Sports betting carries a real risk of loss, and no model guarantees profit. Use only money you can afford to lose, follow the laws where you live, and set the bankroll limits above before enabling any automatic execution.
