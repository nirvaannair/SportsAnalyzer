# Working through the 2026-12-06 reviews, phase by phase

The two reviews are `docs/code-review-2026-12-06.md` (code, security, data, platform) and `docs/ml-model-review.md`
(the models). They are the owner's reference documents and are **never edited**; this file tracks what has been done
about them. Finding ids (R1, L2, M1, S3, …) are the code review's; "ML n" is finding n of the model review.

**One review at a time (owner, 2026-12-08).** Part A works through the code review to the end; Part B, the model
review, starts only after Part A is finished. Each phase is one pull request (or a few), small enough to test and check
on its own.

## Part A: the code review (`docs/code-review-2026-12-06.md`), first

The order follows its "Fix first" table: first what stops the automatic loop or breaks a money rule, then real-money
safety, security, settlement and self-healing, the code review's own model findings (section 5), the end of
API-Football Pro, and tidy-up. Phase 8 is the code review's dashboard items, done in the separate impeccable session.

| Phase | Theme | Findings | State |
|---|---|---|---|
| 1 | Keep the loop running and the money rules on | L1, L2, M1, R2, R12, P1 | **Done** (2026-12-08) |
| 2a | Real money can't be lost or doubled | R1, R6, R7, R8 | **Done** (2026-12-08) |
| 2b | The rest of the real-money path | R3, R4, R5, R9, R10, R11, the money items of R13 | **Done** (2026-12-08) |
| 3 | Only the dashboard can drive the API | S1–S7 | **Done** (2026-12-08) |
| 4 | Settlement and self-healing need no person | L3–L11, D1, D3, D4, D5, D7 | To do |
| 5 | The code review's model findings | M2, M4–M12 | To do |
| 6 | Ready for API-Football Pro ending (2027-01-05) | D2, M3, D6, D8, D9 | To do, **before 2027-01-04** (may jump the queue if phases 2–5 run late) |
| 7 | Settings, platform and the no-hard-coded-values rule | section 7 backend items, the section 9 constants list, P2, section 8 leftovers | To do |
| 8 | The code review's dashboard items (impeccable session) | section 7: error boundary, Settings page saves only changes, empty number fields, 422 messages, Logs "load older", oxlint warnings; P1's Players auto-refresh; R13's Value bets text; section 9's `Matches.tsx` constants | **Done** (2026-12-08); its backend leftovers are listed under phase 7 and phase 11 |

## Part B: the model review (`docs/ml-model-review.md`), after Part A

Several model-review findings are the same problems as code-review findings, so Part A fixes them: ML 1 = M2,
ML 4 = M7, ML 8 = M3, ML 10 = M8, ML 15 = M11, part of ML 3 = M4, part of ML 5 = M9 and L9. Part B starts by checking
those against the model review's own wording, then follows its "Recommended order of work" (its section 8).

| Phase | Theme | Findings | State |
|---|---|---|---|
| 9 | Check what Part A already fixed; add the missing tests | ML 1, 4, 8, 10, 15 (as fixed in Part A); ML 11 | To do |
| 10 | The pick correction is used only when it wins out of sample | ML 2 (time-ordered check, fitted on the back-test's value picks), ML 12 | To do |
| 11 | Uncertainty on every model comparison, used in decisions | ML 9 (stored per-match losses, intervals on the Models page), ML 3, ML 5, ML 7 | To do |
| 12 | Ensemble and neural net | ML 6, ML 7 (ensemble from the global variants) | To do |
| 13 | Smaller items | ML 13, ML 14, ML 16, the review's "smaller notes" | To do |

## Phase 3: only the dashboard can drive the API (done 2026-12-08)

Tests: `tests/test_review_phase3.py`. Helper **v0.1.11** (loads by itself from v0.1.10). Migration `b5d7f9a1c3e6`
(TheSportsDB's key taken out of stored request paths).

| Finding | What changed | Where |
|---|---|---|
| **S1** DNS rebinding: any web page re-pointed to 127.0.0.1 could use the API | Every `/api/` request must name this computer as its host (`app.allowed_hosts`, read-only); CORS allows only the dashboard on those names and `startup.dashboard_port`. | `backend/api/guard.py`, `backend/api/main.py` |
| **S2** any page could read the Stake token and drive the helper's routes | The `/helper/token` route and the unused `stake_client.py` are gone; the Stake tab uses only its own cookie. The helper's routes need this install's **helper secret**: the API makes it once and writes it into the extension's own folder (`extension/helper_secret.json`, git-ignored), which web pages can't read, so there is no pairing step. A helper without it (v0.1.10 and older) gets only the self-update answer from its heartbeat, loads v0.1.11, and from then on sends the secret. | `guard.py` (`helper_secret`, `is_helper`), `heartbeat` in `routes_stake.py`, `extension/background.js` |
| **S3** settings could point the app at files and addresses anywhere | File paths, web addresses (and lists of them, like `news.rss`), `[startup]`, `app.allowed_hosts`, the log secret/redaction patterns and the pinned Stake requests (`stake.bet_operation`, `stake.cashout_operation`, `[stake.bet_options]`) can't be changed from the dashboard (the Settings page shows them locked: "edit in settings.toml"). A pattern setting must compile before it is saved. Data files named in settings must be inside `data/` (`data_file`). A group is locked key by key, never whole because one key in it is a link. | `read_only`, `read_only_keys`, `_patterns` in `routes_settings.py`; `data_file` in `backend/core/settings.py`; `Settings.tsx` |
| **S4** the helper ran any GraphQL the app sent | The helper sends the Stake tab only read-only queries (one or more `query` operations, no `mutation`/`subscription`) and, for an order, only a single mutation named in `extension/allowed_operations.json` (kept equal to `stake.bet_operation`; a test checks). Anything else is refused and recorded as failed. A cash-out sends no request (the tab presses Stake's own button); the cash-out request the app learns is now the exactly named `stake.cashout_operation`. The popup builds its text with DOM nodes, not `innerHTML`. | `readOnly`, `allowedBet`, `readOnlyFlags`, `nextOrder` in `background.js`; `popup.js`; `is_cashout_mutation` in `stake_requests.py` |
| **S5** cross-site requests and GETs that write | A request the browser marks `Sec-Fetch-Site: cross-site` is refused (GETs too), except the helper's (with its secret) and the heartbeat. GETs no longer write: dead training, pattern and scraper runs only *show* as failed on a GET (`show_dead`), and the automation loop saves them each cycle (`reap_dead_runs`); starter strategies are made at API start-up (`ensure_starters`), not on the strategies GET. | `guard.py`; `backend/core/runs.py`; `reap_runs` in `backend/automation.py`; `routes_training.py`, `routes_patterns.py`, `routes_scraper.py`, `routes_strategies.py` |
| **S6** unpinned packages; a crashing server restarted every 5 s for ever | Packages install from `requirements.lock` with `--require-hashes` (the project itself with `--no-deps`). A server that stops by itself restarts after `startup.restart_after_seconds`, doubling after each quick crash (shorter than `quick_crash_seconds`) up to `restart_max_seconds`. Once the API answers `/api/health`, start-up writes that commit to `data/startup/good_commit`; after `rollback_after_crashes` quick crashes in a row the API's window goes back to it (only on a clean checkout of `update_branch`), reinstalls its packages, and remembers the crashing commit (`bad_commit`) so the next start-up doesn't update to it again. | `requirements.lock`, `start.ps1` (`UpdatePackages`, `UpdateCode`, `KeepRunning`), `scripts/keep_running.ps1` |
| **S7** smaller items | The secret filter on everything the helper sends also drops `secret`, API keys, `otp`, `tfa`/2FA, `pin`, passcodes and security codes, by whole words (`vipInfo`, `countryCode` stay). Learn mode stores raw Stake answers only when they carry fixtures, prices or your own bets (no account or profile answers). TheSportsDB's key is added to the path only when sending (`key_in_path`); stored tasks and answers were cleaned. Query parameters are checked: player search is plain text, limits/offsets/tails/days can't be negative and have upper bounds (`app.max_rows`, `max_log_lines`, `max_days`), a log search is at most `logs.max_search_chars` and stops after `logs.search_timeout_ms`, and a time or pattern the database can't use is a 400, not a 500. The legacy API-Football adapter refuses odds endpoints like the collector and no longer declares an odds capability. | `secret_name`, `captured` in `routes_stake.py`; `request_url` in `backend/collector/engine.py`; `backend/api/params.py`; `routes_logs.py`, `logstore.py`; `backend/integrations/api_football.py` |

Not done: signed commits for the self-update (the review lists them as optional; `UpdateCode` already only
fast-forwards a clean checkout of `main`). The player table cache is still refreshed on a GET: it is a derived file,
not data, and that GET can no longer be triggered from another site.

**For the owner:** `STAKE_ACCESS_TOKEN` in `.env` is no longer used by anything: delete that line.

## Phase 2b: the rest of the real-money path (done 2026-12-08)

Tests: `tests/test_review_phase2b.py`. Helper **v0.1.10** (loads by itself from v0.1.9). Migration
`a4c6e8f0b2d4` (`strategies.peak_reset_at`).

| Finding | What changed | Where |
|---|---|---|
| **R3** nothing checked the price at placement | Each order stores its lowest allowed total price (`min_price` = price when made × (1 − `strategies.real.max_price_drop`), 5%). Right before it goes out, the legs' current Stake prices are multiplied and compared with it; a strategy's slip must also still pass its value rule and the "only very sure" rule at the new price. Stake's own price for the placed bet (`potentialMultiplier`, else the legs' odds) is kept as `placed_price` and becomes the slip's price, also for an unknown order matched later. | `price_floor`, `price_problem`, `placed_multiplier`, `record_placed_price` in `backend/execution/reconcile.py`; `LegCheck` in `bettable.py`; `next_order`, `order_result` in `routes_stake.py` |
| **R4** the owner's last manual bet options were copied into every bet | `oddsChange`, `stakeShieldEnabled` and `betType` are pinned in `[stake.bet_options]` and set wherever the learned request has them. | `pin_bet_options` in `stake_requests.py` |
| **R5** any learned mutation with "bet" in its name could become the bet request | Only the mutation named `stake.bet_operation` (`BetSlipFooter_SportBet`, and its `#multi` copy) is the bet request. | `is_bet_mutation` in `stake_requests.py` |
| **R9** a cash-out rolled its payout onto the next slip | A slip with `stake_result = "cashout"` ends its chain. | `_unrolled_wins` in `engine.py` |
| **R10** different strategies bet the same slips | A real slip never uses a Stake outcome another strategy already has real money on in an open slip (`strategies.real.max_strategies_per_outcome`, 1); the Bet slips funnel counts these as "Real money already on it from another strategy". Switched-on strategies with the same setup get a note in each cycle's report. | `real_outcomes_elsewhere`, `same_setups` in `engine.py`; `RULE_LABELS` in `backend/slips.py` |
| **R11** pots mixed paper and real money; the drawdown stop was effectively off | Each strategy has a real-money pot and a paper pot, each from its starting bankroll and counting only its own slips; a slip is sized from its own mode's pot and the stop looks at the current mode's pot. Resume resets the peak (`peak_reset_at`). The strategy card has a "Pause after a drop of" box (the default stays 100%, the owner's choice). | `strategy_bankroll`, `apply_drawdown_stop` in `engine.py`; `bankroll(peak_from=)` in `core.py`; `update_strategy`; `StrategyControls.tsx` |
| **R13** smaller money-path items | Cycle committed inside the lock, plus a Postgres advisory lock (`cycle_lock`). Health strip flags orders "sent" with no answer and shows why a held order waits. An order approved by hand waits through a suspended market, a stale price or a price drop until kick-off (auto orders are blocked as before). `.env` limits that are `nan`, `inf` or negative block real bets. Chain and ladder stakes round down to `strategies.stake_increment` (₹0.01; Stake's own list has stakes like ₹6.99). The daily slip count skips voided slips and starts at midnight in `app.day_timezone` (India), as does the daily real-bet count. A real slip whose Stake result never appears rolls on by our result after `strategies.real.stake_result_fallback_days` (3), with a note. The helper runs only on stake.com, takes orders only after reading the wallet (a logged-out tab can't take and fail one), sends the owner's Stake user id (bet lists under another user are ignored), and an abandoned tick can't free a newer one. Cash-outs go before bets. The manual test list shows only fixtures linked to our matches. 1X2 is mapped by name only (exact, or one name inside the other on one side only; never the list position: on the stored prices this mapped 0 to the wrong side and left 11 of 927 unmapped). Starter strategies are made once and remembered by id. | `engine.py`, `logstore.py`, `guardrails.py` (`day_start`), `core.round_down`, `stake_parse._selection`, `parse_sport_bets`, `routes_strategies._ensure_defaults`, `extension/content.js` |

Not done (the review notes it as the owner's choice only): a daily real-money ceiling in `.env`.

## Phase 2a: real money can't be lost or doubled (done 2026-12-08)

Tests: `tests/test_review_phase2a.py`. Helper **v0.1.9**.

| Finding | What changed | Where |
|---|---|---|
| **R1** a bet Stake took could be recorded as failed, and a chain then bet the same win again | An order sent with no answer becomes **`unknown`**, never `failed`: its slip is not settled, voided or rolled on, and its stake counts as money in play. Only a clear answer from Stake decides (a bet id = placed, Stake's own error list = failed); a broken request, a non-JSON error page or an answer without a bet id is `unknown`. Late answers are accepted and repeated ones change nothing. Unknown orders are matched to your Stake bets (same outcomes, amount, placed just after sending: `stake.clock_skew_minutes`, `unknown_match_minutes`); after `unknown_give_up_hours`, and only once the Active list was read well after the order, one with no match is `failed`. A bet found placed after being given up reopens its slip. The same order always sends the same one-time key (`order_seed`), so Stake can recognise a repeat. The helper keeps every answer in `chrome.storage` and sends it again on each tick until the app has it, taking no new order meanwhile. The Logs health strip lists unknown orders. | `backend/execution/reconcile.py`; `order_result`, `next_order` in `backend/api/routes_stake.py`; `settle` in `backend/strategies/engine.py`; `order_seed` in `stake_requests.py`; `keepResult`, `deliverResults` in `extension/content.js` |
| **R6** order status changes could overwrite each other | Approve, reject and the helper's answer lock the order row while they change it; the helper picks orders with `SKIP LOCKED`; the kick-off expiry only changes an order still queued (`set_status_if`). The "sent, no answer" sweep also runs in every settle, not only when the helper asks for work. | `reconcile.set_status_if`, `sweep_unanswered`; `_transition` in `routes_stake.py` |
| **R7** queued orders ignored later changes | Switching a strategy off or archiving it cancels its queued real orders. Right before an order goes out it is checked again: strategy off or archived → cancelled; an order no person approved that is now above `STAKE_APPROVAL_ABOVE` → back to waiting for approval. A mode change does **not** cancel anything: the owner's rule (2026-12-05) is that slips follow through in the mode they were made in. | `cancel_queued_orders`, `dispatch_problem` in `reconcile.py`; `update_strategy` in `routes_strategies.py` |
| **R8** the helper's self-update was never called | `tick()` calls `selfUpdate` right after a good heartbeat, before any bet starts. v0.1.8 never calls it, so **reload the extension by hand once more** to get v0.1.9; from then on it updates itself. | `extension/content.js`, `extension/manifest.json` |

## Phase 1: keep the loop running and the money rules on (done 2026-12-08)

Tests: `tests/test_review_phase1.py`.

| Finding | What changed | Where |
|---|---|---|
| **L1** one failing step stopped every cycle | The fixtures/predictions refresh and the strategies step now fail on their own: the cycle goes on to results, settling, forward test, retrain, patterns, edge reality and the scraper. A failed refresh is retried after `automation.refresh_retry_minutes`, doubling per failure in a row, capped at `refresh_hours` (no more retrying first thing every cycle). Each strategy runs in its own savepoint: one strategy that raises is recorded (`error` in its report, on Autopilot) and the others still run. The start-up wait is `automation.startup_delay_seconds`. | `backend/automation.py` (`refresh_due`), `_run_cycle` in `backend/strategies/engine.py` |
| **L2** back-test price query passes the 32,767-parameter limit | The match ids go to Postgres as one array parameter (`= ANY(:ids)`), so the query has a fixed number of parameters however many matches the back-test has. The same for Stake's settled-bet linking (`NOT IN` over every bet id). | `backend/database/sql.py` (`any_of`, `none_of`), used in `load_prices` (`backend/evaluation/metrics.py`), `reference_prices.py`, `bet_results.py`, `routes_bet_results.py`, `routes_data.py` |
| **M1** an adopted pattern corrector was never applied live (pattern run #4's float32 error) | Corrected chances are written as float64, and a failure of the live step no longer marks a finished pattern run failed. | `ensemble` in `backend/models/ml.py`, `with_corrected` in `backend/patterns.py`, `_patterns` in `backend/training.py` |
| **R2** "only very sure" and the wallet cap switched off when the wallet reading was missing | The last good wallet reading is kept with its time; a heartbeat without a balance no longer wipes it. Real modes fail closed: with no reading, or one older than `strategies.sure_mode.max_wallet_age_minutes`, sure mode stays on and real slips are blocked. The ₹5,000 test counts the available balance **plus** the stakes of open real slips, so money in flight doesn't switch sure mode off. | `wallet_reading`, `open_real_stakes`, `sure_rule`, `plan` in `backend/strategies/engine.py`; `kept_balances` in `backend/api/routes_stake.py` |
| **R12** `max_over_target = 0` made the slip search loop forever under the cycle lock | The window grows by at least `strategies.simple.min_window_step` per round and stops after `strategies.simple.max_window_rounds`. | `best_chance_multi` in `backend/strategies/core.py` |
| **P1** `cfg()` read two file timestamps on every call | Timestamps are checked at most every `app.settings_recheck_seconds` (1 s); a Settings page save still applies at once. 135,000 calls (one Bet slips request): about 19.5 s before, 0.07 s after. Sharing predictions across strategies within one request (the rest of P1) is left for phase 7. | `settings()` in `backend/core/settings.py` |

## Phase 8: the code review's dashboard items (done 2026-12-08)

Done with the impeccable design skill, inside `DESIGN.md` ("The Evening Ledger"). Checked in the browser preview
against a read-only API (`SA_BACKGROUND=0`, `.claude/launch.json`): all 21 pages draw with no console errors.
`npx oxlint`: 16 warnings → 0. Test: the new log route in `tests/test_eventlog.py`.

| Finding | What changed | Where |
|---|---|---|
| **Section 7** no React error boundary | Every page has its own boundary (keyed by the address) and the whole dashboard has an outer one. A page that throws shows "This page couldn't be drawn" with the error; the sidebar and other pages keep working. A missing setting key gets a "Reload page" action (the dashboard reads settings when the page loads). The crash is sent to the app's log (`POST /api/logs/dashboard`, part "dashboard"), so it shows on the Logs page. | `frontend/src/components/ErrorBoundary.tsx`, `App.tsx`, `main.tsx`, `dashboard_error` in `backend/api/routes_logs.py` |
| **Section 7** the Settings page saved the whole section | Only the values that differ from what was loaded are sent (`changes()`, groups compared key by key; a list is sent whole), so other defaults in the section keep following `settings.toml`. | `frontend/src/pages/Settings.tsx` |
| **Section 7** a cleared number field sent 0 | An empty or non-numeric number box, or JSON that doesn't parse, is marked in red with what to fix, and Save stays off until every value reads ("Fix the highlighted value to save"). Typed text is no longer reformatted while typing. | `Field` in `frontend/src/pages/Settings.tsx` |
| **Section 7** 422 errors showed "[object Object]" | `errorText()` turns FastAPI's list of `{loc, msg}` into one line, e.g. "values: Field required". | `frontend/src/lib/api.ts` |
| **Section 7** Logs "load older" left a gap | While older pages are shown, the newest page is frozen (no re-polling), rows are de-duplicated by id, and "Back to the newest" resumes live updates. | `frontend/src/pages/Logs.tsx` |
| **Section 7** 16 oxlint warnings | State copied from props is reset while rendering (`useResettable`), the Scraper and Training pages follow a newly started run with `useFollowActive`, "now" comes from `useNow` instead of reading the clock in render, the Guide finds its header slot with `useSyncExternalStore`, and `Patterns.tsx` exports only its page. | `frontend/src/lib/hooks.ts` and the pages named |
| **P1** Players re-polled every 15 s | Players, its club list, squads and lineup totals load once (`refetchInterval: false`). | `frontend/src/pages/Players.tsx` |
| **R13** Value bets header described the old value rule; "+-3%" | The slip header says what the strategy really does ("3 matches, total odds 20+ · the likeliest picks, no value rule"); signed values print "+4.2%" / "−3.0%" in green or red; the slip's figures are one joined strip. | `frontend/src/pages/ValueBets.tsx` |
| **Section 9** `Matches.tsx` `edge > 0.05` and `PAGE = 50` | The value flag uses `forward.value_min_edge`; the page size is `ui.matches.page_size`. The Scraper form's 14-day default range is `scraper.form_default_days`. | `frontend/src/pages/Matches.tsx`, `Scraper.tsx`, `config/settings.toml` |

**Not done here, because they need backend work:**
- **ML 9, uncertainty on the Models page:** `/api/models` returns one log loss per model and market, with no
  per-match losses and no intervals, so there is nothing to draw yet. Phase 11 has to store per-match losses (or
  bootstrap intervals) with each backtest and return them; the Models page can then show the interval next to every
  log-loss comparison.
- **Section 7, settings (phase 7):** the API should drop overrides equal to the default or no longer known, check
  ranges, whole numbers and list item shapes, and write `settings.local.json` atomically. The page now sends only
  changes and refuses empty numbers, but a bad value typed in a JSON list still reaches the API unchecked.
- **Health strip:** the planning table listed it for this phase, but the code review has no dashboard item for it;
  R13's "flag orders stuck in sent" is a backend change (`logstore.py`) and stays with phase 2.

