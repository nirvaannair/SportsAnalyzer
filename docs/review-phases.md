# Working through the 2026-12-06 reviews, phase by phase

The two reviews are `docs/code-review-2026-12-06.md` (code, security, data, platform) and `docs/ml-model-review.md`
(the models). They are the owner's reference documents and are **never edited**; this file tracks what has been done
about them. Finding ids (R1, L2, M1, S3, …) are the code review's; "ML n" is finding n of the model review.

Each phase is one pull request (or a few), small enough to test and check on its own. The order follows the code
review's "Fix first" table: first what stops the automatic loop or breaks a money rule, then real-money safety,
security, settlement and self-healing, the models, the end of API-Football Pro, and tidy-up. The dashboard work
(the impeccable redesign) runs in its own session and phase.

| Phase | Theme | Findings | State |
|---|---|---|---|
| 1 | Keep the loop running and the money rules on | L1, L2, M1, R2, R12, P1 | **Done** (2026-12-08) |
| 2 | Real-money orders can't be lost or doubled | R1, R6, R7, R8, R9, R3, R4, R5, R10, R11, R13 (money items) | To do |
| 3 | Only the dashboard can drive the API | S1, S2, S3, S4, S5, S7, S6 (lock file and rollback) | To do |
| 4 | Settlement and self-healing need no person | L3, L4, L5, L6, L7, L8, L10, D1, D3, D4, D5, D7, L11 | To do |
| 5 | Model inputs and corrections are trustworthy | M2 / ML 1, ML 2, ML 3 + M4, ML 4 / M7, ML 5 / L9 / M9, ML 6–7, M5, M6, M8 / ML 10, ML 11, ML 14, M11 / ML 15 | To do |
| 6 | Ready for API-Football Pro ending (2027-01-05) | D2, M3 / ML 8, D6, D8, D9 | To do, **before 2027-01-04** |
| 7 | Settings, platform and the no-hard-coded-values rule | Section 7 backend items, section 9 constants list, ML 16, P2 | To do |
| 8 | Dashboard (impeccable session) | error boundary, Settings page saves only changes, 422 messages, oxlint warnings, Players auto-refresh, Value bets text, uncertainty shown (ML 9), health strip | To do, separate session |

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
