# How SportsAnalyzer works, end to end

Written on 2026-12-04. This follows a match from the first piece of data to a settled bet. The README's
"Project handover" lists what is built and what isn't; this page explains how the pieces fit together.
Every number that controls behaviour lives in `config/settings.toml`. Secrets and money caps live in `.env`.

```mermaid
flowchart LR
  subgraph Sources
    FDCUK[football-data.co.uk<br/>results + closing odds]
    ESPN[ESPN scraper<br/>lineups, events, stats, fixtures]
    API[API collector<br/>API-Football Pro, football-data.org,<br/>OpenLigaDB, TheSportsDB, ClubElo]
    NEWS[News: ESPN + ~80 RSS feeds]
    STAKE[Stake helper in your Chrome tab<br/>prices, balance, your bets, scores]
  end
  RAW[(raw_provider_observations<br/>raw answers, untouched)]
  DB[(Postgres: matches, teams,<br/>players, news, stake_fixtures...)]
  ID[Identity resolution<br/>one team / match / player id]
  FEAT[Point-in-time features<br/>football data only]
  MODELS[Models: Elo, Dixon-Coles, blend,<br/>regression, XGBoost, neural net, ML ensemble]
  CORR[Calibration + pattern corrector<br/>+ selected-pick correction]
  LIVE[Live analysis page]
  STRAT[Strategies<br/>paper / approve / auto]
  EXEC[Bettable checks + .env caps]
  BET[Stake bet from your tab]
  SETTLE[Results, settlement,<br/>forward test, retraining]

  FDCUK --> DB
  ESPN --> DB
  API --> RAW --> DB
  NEWS --> DB
  STAKE -->|prices only| DB
  DB --> ID --> FEAT --> MODELS --> CORR
  CORR --> LIVE
  CORR --> STRAT
  DB -->|Stake price = payout only| STRAT
  STRAT --> EXEC --> BET
  BET --> SETTLE
  SETTLE -->|real results| CORR
  SETTLE -->|new matches| MODELS
```

## 0. The one rule everything is built around

**Models never learn from bookmaker odds.** Prices (Stake's, or the market average) are used in three places
only: to compare with the model's chance (value = chance × price − 1), as the payout of a bet, and in
evaluation (backtests, the edge reality check). `assert_features_odds_free` and the tests enforce this. If the
model learned from prices, it would copy the bookmaker and could never find a price the bookmaker got wrong.

## 1. Where the data comes from

| Source | How it arrives | What it gives | Used for |
|---|---|---|---|
| **football-data.co.uk** CSVs | `import-fdcuk`; current season re-imported every few hours | Every result since 2015/16 in our 10 leagues, shots, corners, cards, **closing odds** | Training targets and features (results); odds go only to evaluation |
| **ESPN** (Scrapy spiders, `backend/scraping/`) | Always-on crawl, newest first; every 6 h the last 10 days and next 14 | Fixtures weeks ahead, lineups, substitution minutes, events, team stats, final scores, ESPN news | Fixtures, player layer, fast scores |
| **API-Football Pro** (until 2027-01-04) | Collector queue (`backend/collector/`), 7,500 requests a day | Fixtures for every season, batched match details (xG, player ratings, lineups, events), coaches, squads, transfers, injuries, hourly current fixtures | "Player ratings" and "Coach" input groups, xG, fast scores |
| **football-data.org** | Collector | Match lists, squads, Champions League games | Fast scores, current clubs, "European games" input |
| **OpenLigaDB**, **TheSportsDB** | Collector | German matches and goal minutes; team metadata | Raw store (parsers partly done) |
| **ClubElo** | Collector | Club Elo histories | Built but blank: the site isn't answering, and it stays off until its method is checked odds-free |
| **News** (ESPN + about 80 RSS/Atom feeds in 5 languages) | News spiders | Headlines naming players as out, doubtful or back; mood; manager and transfer talk | Every match analysis, and the `news_out_n` / `news_out_impact` inputs |
| **The Odds API** (free plan: 500 credits a month) | Collector, planned by kickoff (`backend/collector/odds_api.py`) | 1X2 and Over/Under 2.5 prices from ~20 bookmakers incl. **Pinnacle** for our 10 leagues; BTTS for Stake-linked matches near kickoff; the last price before kickoff | **Prices only**: sharp reference on the Live page, paper payouts where Stake has none, closing-line value on Results |
| **Stake** (your Chrome tab, through the helper extension) | Helper ↔ local API on 127.0.0.1:8000 | Prices for our leagues, your balance, your open and settled bets, Stake's final scores | Prices (payout and value only), execution, settling real bets |

Paid APIs keep their answers in `raw_provider_observations` first, exactly as received, and are parsed from
there. A parser can be fixed and re-run without spending another request.

### How the API collector spends its requests
`backend/collector/engine.py` keeps a queue (`collector_tasks`). Every 20 minutes it re-plans the queue from
settings: which provider, endpoint, parameters and priority. Then it works through the queue:

1. The provider must be switched on (Data sources page), have a key, and have daily budget left. The last part
   of the budget is reserved for "refresh" kinds (current fixtures, scores).
2. Requests are spaced by the plan's own rate limit (read from the `x-ratelimit-*` headers × `rate_share`).
3. Order for API-Football: season 2026 first, then 2025, then 2024 (`season_priority`), and older seasons
   only after those. Only our 10 leagues are fetched. Cups and European competitions are skipped.
4. A league's coverage (`leagues?id=`) is checked first. Endpoints the plan or league doesn't cover are marked
   `skipped` and cost nothing.
5. A stored fixture list queues follow-ups: match details in batches of 20 ids, per-club coaches, squads,
   transfers and injuries (`expand_followups`).
6. Once the newest seasons' details are all in, a retrain starts by itself (`training.retrain_after_new_details`).
7. **The Odds API counts credits, not requests** (markets × regions per price request; match lists are free).
   Each league's match list is fetched every 6 h for free; its prices are queued only when its next kickoff is
   close (`odds_refresh`: within 2 h every hour, within a day every 6 h, within 3 days daily), soonest first. Today's
   allowance = credits left (from the `x-requests-remaining` header) minus a reserve, spread over the days until the
   monthly reset. Prices are only written for matches not yet started, so the last row before kickoff is the
   closing price.

## 2. Identity: one team, one match, one player

Each provider has its own ids and spellings ("Man Utd", "Manchester United", "Manchester United FC").
`backend/identity/` maps every provider's team to one canonical team. It uses **shared results**: two teams
that played the same fixtures on the same dates with the same scores are the same team. Names alone are not
trusted. A mapping is accepted automatically above `identity.auto_accept` with a clear margin over the runner-up.
Unsure ones appear on the Identity review page. Matches are then keyed by (league, date, home, away), and
players by club, name and shirt data.

## 3. How Stake matches are "scanned"

Stake lists 700+ football matches, most of them in leagues we don't model (plus simulated "SRL" games and
e-sports). The app never reads that whole list. This is how a Stake match reaches the analysis:

1. **Learn mode, once.** On the Stake page you switch on Learn mode and browse Stake normally. The helper copies
   the *body* of Stake's own requests (operation name, query, variables), never the headers that hold your login.
   One request it learns is `TournamentIndex`: the page for one tournament.
2. **Price refresh, every 20 minutes** (`stake.price_refresh_minutes`). The app builds one `TournamentIndex`
   request per league from each league's `stake_slug` (e.g. `england/premier-league`). These are our 10
   leagues only, for the market groups in `stake.price_refresh_groups` (home/draw/away, total goals and both teams to
   score) and up to `stake.price_refresh_fixture_limit` matches per league (Stake lists only 10 when it isn't told).
   The helper sends them from your logged-in tab, like Stake's own page would, and posts the answers to
   `/api/stake/helper/prices`. This is read-only: it never bets.
3. **Parsing** (`backend/execution/stake_parse.py`). Each answer becomes `stake_fixtures` (teams, league,
   start time) and `stake_outcomes` (market, selection, price, active, when refreshed).
4. **Linking** (`backend/execution/stake_link.py`). Each Stake fixture is matched to *our* match in the same
   league within ±1 day, by home-to-home and away-to-away name similarity, using every provider's name for a club
   ("QPR", "Queens Park Rangers"). It needs `stake.min_team_similarity` (0.5), a clear margin over the next candidate
   (0.15), and no other club of the league may fit either name as well. Unsure links stay unlinked,
   with the reason saved. Today: 287 Stake fixtures stored, 147 linked; 40 are upcoming.
5. Only **linked, upcoming** fixtures go further. That is the list of about 40 on the Live analysis page,
   instead of 700.

## 4. How a match is analysed

### 4.1 Features (`backend/models/features.py`, `extra_inputs.py`)
For every match, features are computed only from matches played **before** it. Histories are shifted by one
match, so nothing from the match itself or later can leak in. The groups are:

- Form: rolling goals, xG, shots and points.
- Strength: Elo, and attack and defence ratings that allow for the opponent, on goals, on shots on target and on
  **chances created**, the last at three speeds (`features.created_ratings`: normal, long run, lately).
- **Chances created** (`backend/models/chances.py`, 2026-12-25): what each side's chances in a match were worth in goals. A
  score is few goals and much luck; shots on target, big chances and measured xG say more about the next match. What a
  shot on target and a big chance are worth is learned from our own results, for each season from earlier seasons only.
  The models use 70% of that number and 30% of the goals scored (`features.chances`).
- Rest days and schedule.
- Home and away splits.
- Head to head.
- Team stats.
- Lineups and the player layer: player impact from with/without minutes, missing regulars.
- News availability: out and doubtful players weighted by impact.
- European games.
- API-Football player ratings: squad, available XI, share of missing minutes.
- Coach: days in the job, changes this year.
- Match-stats form from Bzzoiro Sports Data (2026-12-10, free, every league from 2015/16): shots, shots inside the
  box, big chances, possession, pass accuracy and final-third entries, for and against, plus measured xG form. Same
  weighting as API-Football's match-stats form, but its own figures. Keeps going after API-Football Pro ends.
  Raw stats only: never its odds, forecasts, ratings or estimated xG.
- **Known days before kick-off** (`backend/models/prekickoff.py`, 2026-12-09; the model review found most of the
  gap to the bookmakers is already there days before the match):
  - **Squad strength:** who is in the club's squad on the match day, rated by those players' stats **last
    season** in our leagues (rating, goals + assists per 90, games, share in a top division), over the
    `features.squad.players` most-used. The squad starts as last season's players at the club where they played
    most, then every transfer dated on or before the match day and every squad list (from the day after it was
    first seen) moves players.
  - **Squad changes:** players signed and gone since the club's last match of last season (or
    `features.squad.change_window_days`), their games and quality last season, and the share of last season's
    minutes still at the club.
  - **Last season's quality:** last season's final table (points and goal difference per game, place, home or away
    points per game), the season before's points per game, last season's xG per game, promoted / relegated.
  - Point in time: season totals are end-of-season figures, so only the previous season's are used, and only once
    fetched after that season ended. A club whose transfer list is older than
    `features.squad.transfers_max_age_days` has an unknown squad. After API-Football Pro ends the 2026/27 totals
    stay mid-season, so from 2027/28 these groups go blank and auto-selection drops them by itself.
- **What's at stake** (`backend/models/stakes.py`, 2026-12-19): each side's league table before the match, built
  from our own results on earlier days: share of games left, points needed to reach the next place that matters
  (title, Europe, promotion, play-offs; `features.stakes.lines`) and the cushion over the one below, whether it still
  plays for anything, and per match who still does. In the back-test the models fell twice as far behind the prices
  in a season's last three rounds, mostly in games where one side had nothing left to play for. Needs no provider,
  so it keeps working after API-Football Pro ends. The pattern finder can also cut on it (`motivation`,
  `dead_rubber` facets).

Each group can be switched on or off. The weekly training's auto-selection keeps a group only if it improves
held-out seasons (`select_feature_groups` in `backend/training.py`):
- **Tested with the live model.** Since 2026-12-10 the test uses the families the live ensemble is made of
  (`training.auto_select_family = "live"`, now the neural net), not always XGBoost. The inputs should suit the model
  that predicts.
- **Alone, then together.** Each group is first tested alone against no extra groups. Then forward selection runs:
  starting from the groups that helped alone, the group that lowers the loss most is added, one at a time, while it
  lowers it at all (at most `auto_select_max_added`). The longest run of additions whose gain together clears the
  same bar (`auto_select_min_gain` and its interval above zero) is kept. Several gains that each look like chance can
  add up this way, and a group can count only next to another.
- **Two runs must agree** before a group goes in or out of the live models (model review ML 3). The groups are always
  chosen on seasons before the three the back-test reports.

**Recent matches can count more** (`training.<family>.recency_half_life_days`, since 2026-12-10). A match that many
days older than the newest training match counts half. The default is 0 (every match counts the same), and automatic
tuning searches 0, 1, 2, 4 and 8 years for each model and adopts one only if it clearly predicts better.

### 4.2 Models
| Model | What it is |
|---|---|
| Elo | One rating per team across divisions, with home advantage and goal-difference scaling |
| Dixon-Coles | Attack and defence strengths per team, fitted per country over both divisions, older matches weighted less; since 2026-12-25 on chances created instead of goals. Gives the full score grid, so 1X2, O/U 2.5 and BTTS all come from it |
| Blend | Elo and Dixon-Coles combined |
| **Regression** (2026-12-25) | One model for all leagues, on every input (`backend/models/regression.py`). Two regressions, firmly held back (ridge) and averaged: one goes straight to the chances, the other to each side's chances created, from those to the chance of every score, and from there to the markets. Trains in seconds on the processor and predicts unseen seasons better than XGBoost, the neural net or both |
| XGBoost (GPU) global / per league / auto | Trained on all features. "Global" learns from all leagues on one scale; "per league" is fine-tuned on one league; "auto" picks whichever did better on earlier seasons |
| Neural net (GPU) global / per league / auto | The same three variants as XGBoost |
| **ML ensemble** (default, the betting model) | Average of the regression and the global XGBoost and neural net models (model review ML 6/7); a model is left out unless it clearly lowers the ensemble's back-test log loss (on 2019/20-2026/27 that left the regression alone): by at least `training.ensemble_min_gain` (0.0003, the input groups' bar) with its interval above zero. Lowest backtest log loss on all three markets |

Validation is **walk-forward by season**: to predict season S, a model is trained only on seasons before S.
Those out-of-sample predictions (about 32,000 matches) are the backtest that every model is judged on.

**How the model settings are chosen: automatic tuning** (`backend/models/tuning.py`, `[tuning]`, since
2026-12-09). Until then, XGBoost's and the neural net's settings were set by hand and never searched. Now each
training run tunes them when due: every `tuning.every_days` (28), when the input groups training chose have changed,
or when the run's "Tune the model settings" box is ticked. A model that was never tuned is tuned at the next run, on its
own (the regression, since 2026-12-25: how firmly each part is held back). It works on the chosen inputs, for each model:
1. **Seasons.** The latest `training.auto_select_holdout_seasons` (3) stay out, as for the input selection, so the
   seasons the app reports on are never the ones the settings were chosen on. Of the seasons before them, tries are
   scored on the `search_seasons` (2), and the best are checked on the next `confirm_seasons` (1).
2. **Search.** Each try is a walk-forward back-test of the global model: each search season is predicted by a model
   trained only on earlier seasons. The score is the held-out log loss averaged over 1X2, O/U 2.5 and BTTS. Try 0 is
   the settings in use. Half the tries are drawn at random from the ranges in `[tuning.space.*]`, and the other half
   near the best so far: XGBoost's learning rate, tree depth, minimum leaf weight, row and input sampling, and L2
   penalty; the neural net's learning rate, width, blocks, dropout, weight decay and batch size.
3. **Check.** The `top_k` (3) best tries and the settings in use are scored again on the check season, which the
   search never saw, over `confirm_seeds` (2) seeds. A try that was only lucky in the search drops out here.
4. **Adopt.** The best checked try is adopted only if it beats the settings in use by `tuning.min_gain` (0.0003, the
   same bar as an input group), with the interval of its per-match gain above zero. Otherwise nothing changes.

Adopted values are saved in `data/tuned_settings.json`, which sits between `config/settings.toml` and your own
Settings-page changes. A setting you change yourself is never tuned and always wins. The back-tests and the final
fit of the same run already use what was adopted. A saved neural net keeps the shape it was trained with, so the live
model still loads after tuning changes the width or the number of blocks. The Training page shows the settings in
use and where each one comes from, and each run's tuning: the tries, the checks and what changed. The back-test
seasons before the three held out include the ones tuning was scored on, so their scores are slightly flattering;
the latest three are not.

**What a training run stores** (since 2026-12-25). A model's new back-test and its new chances for the upcoming matches
replace the old ones in one step, so a strategy never bets one model's chances with the correction learned from another's
back-test. The rows are counted back afterwards. The run also saves the inputs of the upcoming matches
(`data/live_features.pkl`), from which Live analysis and Bet slips work out why a match has its chance; between training
runs the prediction refresh renews them.

Still set by hand: Elo's K = 20 and home advantage, Dixon-Coles' 365-day half-life, and the feature settings in
`[features]`. Two values were set by measurement, and the comment beside each in `config/settings.toml` says so: the
neural net's starting learning rate (0.0003) and the walk-forward refit on every row (about 0.001 log loss).

**Expected goals** are shown for information. The regression, XGBoost and the neural net predict them with their own outputs, so
they can differ from the same model's Over 2.5 chance (XGBoost: by 2.9 points on average, by more than 7 points in
6% of matches). Bets only ever use the chances. Each back-test stores the gap as `goals_consistency` (model review
ML 13). Dixon-Coles derives everything from one score grid, so its gap is 0.

**European matches input** (`europe` group, off): for knockout rounds, the "days until the next European match"
came from fixtures that were not always known on the day. The group stays off. Before it is switched on, that
input would have to use only fixtures published by the match date.

### 4.3 From raw chance to the chance the strategies use
1. **Forward-test calibration** (`backend/forward.py`). Every model's live prediction for every upcoming match
   is locked at kickoff and scored afterwards. Once a model has enough settled matches, a temperature is fitted.
   It softens an over-confident model and sharpens a timid one.
2. **Pattern corrector** (`backend/patterns.py`). This looks for segments where the betting model was wrong
   (e.g. a league or a feature range). A segment counts only if it was found on earlier
   seasons and confirmed on later ones. The corrector is adopted per market only if it beats the raw model on
   held-out seasons (today: BTTS only).
3. **Selected-pick correction** (`backend/evaluation/picks.py`). The picks a strategy chooses are, by
   construction, the ones where the model is most above the price. That is often where the model is too
   optimistic (the winner's curse). A logistic map `logit(p') = a + b·logit(p) + league offset` is fitted on
   the walk-forward back-test's value picks (about 34,000: the model said 38%, they won 31%) and every settled
   live pick, and pulls those chances down. Since 2026-12-09 (model review ML 2) it is **used only while it is
   confirmed live**: the map fitted on the back-test picks dated before the first live pick must lower the live
   picks' log loss by `picks.min_logloss_gain` (on 2026-12-09: 0.6001 → 0.5908 on 1,618 live picks). It works on
   the model's own chance, before the pattern corrector and the temperature (ML 12), so those layers never stack
   on a bet. It is applied **per selection**, so after correction home/draw/away no longer add up to 100%. That
   is expected.

   **What a live pick counts for.** Where the back-test has picks (1X2, over/under), each settled bet leg and forward-test
   pick counts `picks.live_weight` (10) back-test picks. Both teams score has no old prices, so no back-test: since
   2026-12-24 only bet legs that were value picks teach it, once each, and it mostly borrows from the other markets.
   Before that it had learned from legs bet as the likeliest and raised high chances (60% to 61%; now 50%).

   **When it is refitted:** right before strategies bet, and after the forward test, whenever something it rests on
   changed. Until 2026-12-24 only after the forward test, so the first cycle after a training run bet with the previous
   run's correction.

   **What it can't do** (tested 2026-12-24, README): be right on the picks that pass the value rule. It is about right on
   value picks as a whole, but the rule then keeps those with the highest prices, where the model is wrong most often.
   In held-out seasons they were said to win 33.0% and won 28.5% in 1X2, 44.7% and 37.2% in over/under. Fitting on
   those picks only moves the problem to the next ones, because the chance may never see the price.

### 4.4 Value, and what a claimed edge is really worth
`value = corrected chance × Stake price − 1`. A strategy bets when value ≥ its `min_edge`.

**The edge reality check** (`backend/evaluation/edge_reality.py`, added 2026-12-04) asks how bets with each
claimed edge actually did in the backtest, at closing prices between 1.3 and 6.0. It uses the ML ensemble:

| Claimed edge | Bets | Model said | Won | Return |
|---|---|---|---|---|
| 0–5% | 19,239 | 42.7% | 39.7% | −4.7% |
| 5–10% | 12,442 | 42.2% | 36.3% | −7.9% |
| 10–15% | 7,113 | 41.7% | 34.0% | −8.7% |
| 15–20% | 4,270 | 41.1% | 32.9% | −6.3% |
| 20–30% | 4,030 | 39.9% | 28.9% | −10.3% |
| 30–50% | 2,117 | 38.7% | 24.8% | −13.0% |
| over 50% | 523 | 39.1% | 21.0% | −9.3% |

**How betting rules are compared** (2026-12-25): by the value of the price taken against the closing price with its margin
removed (price x fair closing chance - 1). Wins and losses would need tens of thousands of slips to tell two rules apart.
By that measure "value on every leg, then the best chance" is the best rule tested (-3.1% ±0.7 a slip of 2 matches, -5.2%
±1.3 of 3 matches, at average bookmaker prices); no rule was above zero. The table and the rules tested are in the README
("A better model from data we already had"). That rule alone bet on few match days, so since the same day two milder steps
follow it (section 6, "Three steps to a slip").

**No edge level has made money yet, and bigger claimed edges lost more.** A large edge mostly means the model is
wrong about that match, not that the bookmaker is. These are raw-model numbers: the pick correction above exists
to shrink exactly these edges. The Live page now shows this table and, next to every price, the line for its
own band.

## 5. The Live analysis page
`/api/live` (`backend/api/routes_live.py`) builds, for each linked upcoming Stake fixture, the six steps the page
animates:

1. **Data**: what's known about this match.
2. **Reasons**: the strongest feature differences.
3. **Every model's chances.**
4. **Patterns**: which past-mistake patterns apply.
5. **Chance vs Stake's price**: raw → corrected chance, Stake price, value, and the backtest line for that edge.
6. **Decision**: would a strategy bet it, and why not if not.

Stake prices exist for 1X2 only (the price refresh fetches the `winner` group, see §8). Where Stake has no price,
the row shows The Odds API's market average marked "paper only": paper bets may use it, real bets never do
(`backend/execution/bettable.py`). Each row also shows the sharp price (Pinnacle) and its fair chance with the
margin removed (blue line on the bar), the best price and the market average.

### 5.1 The Performance report page: is any of it working?

The Analysis → Performance report page (`backend/evaluation/performance.py`, `/api/performance/report`) judges the
models and the bets on **live matches only**: predictions locked at kick-off and played afterwards, never the
back-test. Every figure carries a range (about 95%, `evaluation.interval_z`); a range that crosses zero means the
result can't be told from luck yet, and the page says so instead of guessing. It answers five questions:

1. **Do the models predict better than the bookmakers?** Each settled match is scored twice: with the model's chances
   and with the bookmakers' closing prices, their margin removed. The gap per match (positive = the model was closer
   to what happened) is shown with its range, for 1X2 and Over/Under 2.5. This is the clearest test of an edge.
2. **Do they predict as well live as in the back-test?** The live log loss's range against the latest finished
   training run's back-test: "worse" means the back-test flattered the model.
3. **Are the chances honest?** Calibration: predictions grouped by the chance given, against how often it happened,
   each group with its range. A group whose range misses the line is clearly off.
4. **Do the bets make money?** The forward test's pretend value and favourite bets (every match, one unit), and the
   strategies' slips in paper and real money: return per unit staked with its range, the return the model *claimed*
   (its chance × the price − 1) against what it got, and the hit rate against the chance it gave. Split by claimed
   edge, price, market and league.
   **Worth at the closing price** (since 2026-12-25) is the measure to judge betting rules by: the price taken × the
   bookmakers' closing chance, their margin removed, − 1. The last price before kick-off is the best estimate of the real
   chance there is, so this says what a bet should return in the long run without waiting for luck to even out: a 3%
   return shows after about 16 bets, by wins and losses after about 13,000. A slip multiplies its matches and counts
   only if each had a closing price; the same slip of several strategies counts once in the total.
5. **How long until we can tell?** The matches (or bets) needed before a real gap of `performance.detect_logloss`
   (or a return of `performance.detect_roi`) would clear its range at the spread seen so far.

Prices are used here only to score and to pay out, never as model inputs. Settings: `[performance]`.
`strategies.default_model` is the model reported in depth.

## 6. Strategies and auto-betting

`backend/automation.py` runs inside the API server. Every 15 minutes it:

1. Loads final scores (ESPN, football-data.org, API-Football, Stake, and football-data.co.uk every few hours).
   The first source to report sets the score; later ones are compared and disagreements flagged.
2. Settles open bets and every leg (`backend/bet_results.py`). Real legs are checked against Stake's own result.
   Then it refits the pick correction (4.3) if a pick settled, a training run replaced the back-test, a setting changed
   or the app was started, so strategies never bet a new model's chances with the old correction. If the refit after a
   training run fails, nothing is bet until it works.
3. Pauses strategies past their drawdown stop.
4. Runs each **enabled** strategy (`backend/strategies/engine.py`):
   - Gather candidates: upcoming matches within `strategies.lookahead_days`, the strategy's model, corrected
     chances, and Stake prices (for paper, the market average when Stake has none).
   - Singles: the best-value picks above `min_edge`. Multis: a search for the slip closest to the target odds
     (e.g. 15.0 for Compounder) where the whole slip still has `min_edge` value, legs from different matches.
   - **Every strategy uses the simple setup** (since 2026-12-04 the card has only matches per slip, total odds at max,
     stake per slip, slips per flow and flows per day; `apply_simple_setup` sets the rest). Every pick is also checked by the other models in
     `strategies.simple.check_models`: it is dropped when fewer than 3 have it. A pick another
     model is more than 10 points less sure of counts as disputed, and may be bet (paper since 2026-12-24, real slips
     since 2026-12-25; `real_max_disagreement` = 0.10 brings the old rule back). Stakes run as **flows** (compounding chains): a new flow stakes the stake per slip; when a slip wins, its
     stake and winnings go on the next slip of that flow (`strategy_bets.chain_from`, `flow_step`); a loss ends it, and
     after **slips per flow** slips it stops and its winnings are banked. **Flows per day** new flows may start a day
     (a win rolling on is never a new one); they run at once, within the strategy's pot and the `.env` caps.
   - **Simple setup** (`pick_by = "chance"`, the default way to set a strategy up since 2026-12-04): you give the
     **number of matches and the total odds at most, together** (owner, 2026-12-04; a maximum since 2026-12-09), the
     stake per slip, slips per flow and flows per day. `best_chance_multi` searches every combination of that many matches
     (one pick per match, any market, each priced within the strategy's odds per match) for the slip whose total odds
     are **at or under** the maximum with the **highest chance of winning** by the model. Total odds 0 = no limit: the
     likeliest pick of each match. **Value on every leg** (owner, 2026-12-19): only picks whose corrected chance x
     price - 1 is at least `strategies.simple.min_leg_value` (0 = fair value by that chance; in past seasons such legs
     still lost 8-13%, see 4.3) can go on a slip; the best chance decides among them. Before that there was no value
     rule, and by the app's own corrected chances each slip was expected to lose 25-37% of its stake. Each slip uses
     matches not already on an open slip.
   - **Three steps to a slip** (owner, 2026-12-25: "it is still not making any bets"), each only when the one before
     finds none: (1) the strategy's number of matches with that value; (2) fewer matches, down to
     `strategies.simple.min_legs` (2), with the same value (`fewer_matches`); (3) two matches with value by the model's
     **own** chance, before the correction (`own_value_step`, `min_leg_own_value`). The correction is fitted on picks
     with exactly that value, so asking for value again after it left almost no picks. In past seasons the three steps
     bet on 84% of the match days instead of 20% (Compounder) at about the same loss per slip (-5.6% against -5.3%). Step
     3 is never used in only-very-sure mode.
   - Stake size: flat, Kelly or compounding from the strategy's pot (`reinvest_pct` of each win goes back in).
   - Mode decides what happens next. **Paper** only records it. **Approve** creates a Stake order that waits for
     your click on the Approvals page. **Auto** creates an already-approved order, unless the stake is above the
     approval limit (STAKE_APPROVAL_ABOVE): that one waits for your click too.
   - Above a ₹5,000 wallet, only "very sure" picks are allowed (`strategies.sure_mode`).
5. Retrains when due (a run that is due waits while a game or another program uses the graphics card or memory is short,
   at most `training.wait.longest_days`), runs the forward test (and refits the pick correction on what that settled), re-mines patterns,
   refreshes the edge reality check, and keeps the ESPN scraper going.
6. Every 6 hours it refreshes fixtures and re-predicts every upcoming match, and sooner (at most hourly) once new final
   scores are in, so form, ratings and tables include the latest results before strategies bet. This takes minutes of
   heavy work, so since 2026-12-25 it runs in a process of its own at low priority (`backend/refresh.py`): the pages stay
   fast meanwhile. The Overview page's "Learning from results" card shows where every score and settled bet goes:
   predictions, the pick correction (every cycle) and training (weekly).

## 7. How a real bet goes out (and what stops it)

A real order is only sent if all of these hold:

- **Execution is ON** on the Stake page. It is the master switch.
- **Your Stake tab** is open with the helper connected. The helper polls the app for the next approved order and
  places it with Stake's own learned bet request (`BetSlipFooter_SportBet`), from your session. The app never
  holds your password or token.
- **Bettable checks** (`backend/execution/bettable.py`) pass when the slip is built and again just before sending:
  - the outcome is open on Stake at its last refresh (no price-age limit since 2026-12-04: Stake bets at its own
    current price);
  - Stake's kickoff is at least 10 minutes away and within 3 hours of ours;
  - it is the same league, with home-to-home and away-to-away names matching;
  - both teams are in a tracked division.
- **Optional `.env` caps** (none set by default since 2026-12-05): `STAKE_MAX_BET` per bet, `STAKE_TEST_BUDGET` in
  total and `STAKE_MAX_BETS_PER_DAY`; the Stake wallet always caps a real stake. Approval is needed above
  `STAKE_APPROVAL_ABOVE`.

Results come back through the helper reading your **Settled** bets list every 10 minutes. Each leg is then
compared with our own score.

## 8. Things that looked odd on the Live page, explained

| What you saw | Why | Status |
|---|---|---|
| Home/draw/away corrected chances don't add to 100% | The pick correction is applied to each selection on its own, the same way the strategies use it | Expected; the page says so |
| Big "value" such as Bayern draw +12.9% | The raw model gives 15.8% against an implied 10.9%. The backtest says such edges have lost money | Reality check now shown next to every price |
| O/U and BTTS rows say "no Stake price" | Stake hasn't opened that market for the match yet, or closed it | The Odds API's market price is shown instead (paper only); Stake's price appears with the next refresh after it opens |
| Montpellier–Nantes: Stake 00:30, ours 18:30 | Our kickoff time (from a fixture source) disagrees with Stake's by 18 hours. The link is by date ±1 day, so it still linked | A real bet is blocked by the 3-hour kickoff check; the time source should be fixed |
| Sources: "Coach histories 0", "ClubElo 0" | Coaches are queued behind the 2026/25 match details; ClubElo's site isn't answering | Filling as the collector works through the queue |
| 700 matches on Stake, ~40 analysed | Only our 10 leagues are fetched and only linked upcoming ones are shown | By design |
| No simulated SRL games appear | SRL fixtures are in other tournaments and are never fetched | Checked: all linked fixtures are real league matches |

## 9. Seeing what went wrong: the log

Every part of the app writes to one log, the `log_events` table (`backend/core/eventlog.py`). Each event has
a time, a level, the part it comes from (component), a message, the run / order / match / bet it concerns,
details and, for errors, the traceback. Secrets are masked before anything is saved.

- The automation loop writes one event per step per cycle (`results`, `strategies`, `retrain`, `forward`,
  `patterns`, `edge_reality`, `scraper`...), so "when did settling last work?" has an answer.
- Every Stake order and strategy bet status change is an event, with its order and match id.
- Training, pattern and scraper processes log with their run id; start.ps1 and stop.ps1 log their steps.
- The Stake helper reports its failed requests; its heartbeat shows when it connects or reports an error.

Writing never waits: events go on a queue and a background thread saves them. If the database is away they wait
in `data/logs/spool.jsonl`. Old events are deleted by the automation loop (`[logs]` in the settings).

Read it on the **Logs** page (with a health strip that flags a stalled automation cycle, failed steps, training
runs whose process died, approved orders that were never sent) or in the **log window**: `salog`, a Rust tool in
`tools/salog/`, opened by start-up and by the Logs page, or by hand with `.\salog.ps1 follow`,
`.\salog.ps1 summary` or `.\salog.ps1 errors --since 1d`.

## 10. Where to look in the code

| Step | Code | Page |
|---|---|---|
| Collector | `backend/collector/engine.py`, `providers.py`, `af_details.py` | Data sources |
| Scraping | `backend/scraping/` | Scraper, Team news |
| Identity | `backend/identity/` | Identity review |
| Features and models | `backend/models/` (chances created: `chances.py`, the betting model: `regression.py`) | Models, Training |
| Training | `backend/training.py` | Training |
| Forward test, calibration | `backend/forward.py` | Forward test |
| Patterns | `backend/patterns.py`, `backend/models/patterns.py` | Patterns |
| Pick correction, edge reality | `backend/evaluation/picks.py`, `edge_reality.py` | Results, Live analysis |
| Strategies | `backend/strategies/` | Overview, Autopilot, Bet ledger |
| Stake | `backend/execution/`, `backend/api/routes_stake.py`, `extension/` | Stake |
| Automation loop | `backend/automation.py` | Overview → System |
| Log | `backend/core/eventlog.py`, `logstore.py`, `tools/salog/` | Logs, log window |
