# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One user: the owner, who built the system for themselves and runs it on their own Windows laptop. Nobody else uses or sees it. The owner is not a professional bettor or data scientist and is new to the tooling, but now knows the app well.

They view the dashboard only on that laptop (localhost:5173); phone and tablet use do not matter.

Their jobs, in order of importance (confirmed 2026-12-06):
1. **Understand why.** Read the reasoning behind every match, bet slip, leg and model result: match analysis, bet slip reasoning, models, patterns, training progress.
2. **Act on bets.** Approve bets that wait for a click, cash out, switch strategies on and off and set their mode (paper / approve / auto) and reinvest %.

Quick health checks and fixing data problems happen too, but they are secondary jobs.

## Product Purpose

SportsAnalyzer is a local football analytics and betting system. It collects data from free sports-data APIs, the API-Football Pro plan (until 2027-01-04) and in-app Scrapy scrapers. It reconciles that data into one model of teams, players and matches, runs statistical and machine-learning models to estimate match probabilities, compares them with Stake's prices to find value, and places and tracks bets on Stake in INR, with compounding.

Success means the app runs everything itself: collecting, predicting, betting, settling and retraining without a person or the assistant having to act. The dashboard lets the owner see, trust and steer that automation.

## Positioning

The models never learn from bookmaker odds. Odds are only the price used to judge value, never a model input or a target the predictions are pulled toward. A tool that leans on the market cannot honestly claim this. The app also reports honestly when it has no edge: backtests, the edge reality check and closing-line value are shown even when they are unflattering.

## Operating Context

- Started and stopped from one desktop shortcut. It runs Docker Postgres, the FastAPI server, the Vite dashboard, a log window, and the owner's logged-in stake.com tab in Chrome with the SportsAnalyzer Stake Helper extension.
- Background jobs run on fixed schedules: settling bets and running strategies every 15 minutes, re-predicting every 6 hours, plus the free-API collector, the always-on scraper and GPU training runs.
- Real bets go out only from the owner's own Stake tab through the extension, only when Execution is switched on, and within the `.env` caps. Bets above the approval threshold always wait for the owner's click, even in Auto. Cash-outs happen only on the owner's click.
- The scope is 10 leagues (the top tier and second tier of England, Spain, Italy, Germany and France) and three markets: 1X2, Over/Under 2.5 and BTTS. Amounts are in INR (₹).
- Dashboard sections: Betting (Overview, Live analysis, Bet slips, Autopilot, Matches, Value bets, Bet ledger, Results, Stake), Analysis (Models, Forward test, Patterns, Training, Players, Team news), System (Data sources, Scraper, Identity review, Logs, Settings).

## Capabilities and Constraints

- Every tunable value lives in `config/settings.toml`, which can be edited on the Settings page. The UI reads values through `setting('section.key')`. Nothing is hard-coded.
- Bookmaker prices are read only by evaluation, strategy and execution code. Model and feature code never touch them (enforced by `tests/test_odds_firewall.py`).
- When the Stake wallet is above ₹5,000, strategies bet only on picks with a corrected chance of 80% or more that also have value.
- The compounder strategy stays on Auto (the owner's decision of 2026-12-04).
- The repository is public. Secrets never go in the UI source or in git.
- Anything that needs a person or the assistant to step in counts as a bug. The UI should show the state of the automation, not ask for routine chores.

## Brand Commitments

- Name: **SportsAnalyzer**. The favicon mark is at `frontend/public/favicon.svg`.
- Voice: plain English, with no jargon unless it is explained. Labels say what something does or means for the owner's money.
- Plain-English guides stay on every page, but quieter (confirmed 2026-12-06). They should be tucked away so the numbers and reasoning come first, and still be easy to open. The live Good / Medium / Needs-work verdicts are part of this.
- The owner asked for a polished, clean, minimal dashboard with dark mode (stated in the README brief).
- **Conventional look, chosen on purpose (2026-12-06).** Offered distinctive visual worlds, the owner picked the category standard: a first-class dark analytics product played straight, with no themed costume. The quality bar is **Stripe Dashboard** (money-first clarity, dense precise tables, clear states) and **FotMob / Sofascore** (football fixtures, scores and match stats that read at a glance).

## Evidence on Hand

- Real data in the local database: years of results and odds across the 10 leagues, API-Football fixtures and player data, scraped ESPN lineups and events, and news from more than 40 sources. The README "Status" table records current counts.
- Real backtest, forward-test, calibration, edge-reality and CLV numbers come from the API. Show these as they are. They currently show the models behind the market on several measures, and the UI must not dress that up.
- There are no testimonials, users, press or marketing claims, and none should be invented. This is a personal tool, not a product for sale.

## Product Principles

1. **Reasoning is the product.** Every number the owner acts on should be traceable to why it exists: which model, which inputs, which pattern, and why a pick was chosen or rejected.
2. **Honest over flattering.** Losses, missing edges, stale data and failures are shown plainly and promptly, never hidden or softened.
3. **Money actions are deliberate.** Approving, cashing out and switching modes are clear, confirmable and impossible to trigger by accident. Automation status is always visible.
4. **Automatic by default.** The dashboard watches and steers the automation. It does not hand the owner routine chores.
5. **Plain words, quietly offered.** Explanations are there whenever they are wanted and stay out of the way when they are not.
