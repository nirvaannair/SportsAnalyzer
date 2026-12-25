export type Health = {
  status: 'ok' | 'degraded'
  database: { ok: boolean; error: string | null }
  time: string
}

export type Provider = {
  name: string
  label: string
  configured: boolean
  observations: number
  last_received_at: string | null
}

export type Summary = {
  teams: number
  matches: number
  odds_quotes: number
  first_match: string | null
  last_match: string | null
  identity_review: number
}

export type CompetitionSeason = { start_year: number; label: string; matches: number; latest: string | null }
export type Competition = { code: string; name: string; country: string; tier: number; seasons: CompetitionSeason[] }

export type MatchRow = {
  id: number
  date: string
  kickoff_at: string | null
  status: 'finished' | 'scheduled'
  home: string
  away: string
  home_goals: number | null
  away_goals: number | null
  ht_home_goals: number | null
  ht_away_goals: number | null
  odds_1x2: { bookmaker: string; kind: 'open' | 'close'; home: number; draw: number; away: number } | null
  prediction: Prediction | null
}

export type Prediction = {
  source: 'live' | 'backtest'
  p_home: number
  p_draw: number
  p_away: number
  p_over25: number | null
  p_btts: number | null
  exp_home_goals: number | null
  exp_away_goals: number | null
}

export type Score1x2 = { logloss: number; brier: number; rps: number; accuracy: number }
export type ModelSummary = {
  model: string
  created_at: string
  default: boolean
  live_trained_until: string | null
  params: Record<string, unknown>
  metrics: {
    n: number
    '1x2': Score1x2
    baseline_1x2: Score1x2
    ou25_logloss?: number
    btts_logloss?: number
    calibration_1x2: { bucket: string; predicted: number; observed: number; count: number }[]
    by_season: ({ season: number; n: number } & Score1x2)[]
    by_league: ({ league: string; n: number } & Score1x2)[]
    market_reference_1x2?: (Score1x2 & { n: number; method?: string }) | null
    market_reference_ou25?: { logloss: number; n: number } | null
    goals_consistency?: { mean_gap: number; share_far: number; n: number } | null
    simulated_bets?: { market: string; edge_threshold: number; bets: number; profit_units: number; roi: number }[]
  }
}

export type Interval = { n: number; mean: number | null; low: number | null; high: number | null; clear: boolean }
export type ModelComparison = {
  reference: string
  markets: string[]
  models: Record<string, Record<string, Interval & { model: number; reference: number }>>
}

export type Candidate = { team_id: number; name: string; fixture_score: number | null; name_score: number }
export type PendingMapping = {
  id: number
  provider: string
  provider_id: string
  label: string
  country: string | null
  fixtures: number
  candidates: Candidate[]
}
export type UnsureMapping = {
  id: number
  provider: string
  label: string
  team_id: number
  team: string
  method: string | null
  confidence: number
}

export type TeamMergeRecord = {
  id: number
  drop_name: string | null
  keep_name: string | null
  provider: string | null
  votes: number | null
  merged_at: string
  undone_at: string | null
  matches: number
}

export type IdentityReview = {
  pending: PendingMapping[]
  unsure: UnsureMapping[]
  merges: TeamMergeRecord[]
  counts: { provider: string; status: string; method: string | null; count: number }[]
}

export type ScrapeRun = {
  id: number
  spider: string
  args: { leagues?: string; date_from?: string; date_to?: string; refetch?: string }
  status: 'queued' | 'running' | 'loading' | 'finished' | 'failed' | 'stopped'
  stats: {
    requests?: number
    responses?: number
    cached?: number
    items?: number
    items_by_type?: Record<string, number>
    errors?: number
    http_errors?: Record<string, number>
    loaded?: Record<string, number>
  }
  message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}
export type ScrapedItemRow = {
  id: number
  run_id: number | null
  spider: string
  type: string
  key: string
  url: string
  scraped_at: string
  loaded: boolean
  summary: string
}
export type ScraperTotals = {
  items_by_type: Record<string, number>
  details_waiting_for_team_links: number
  players: number
  matches_with_lineups: number
}

export type StakeStatus = {
  helper: { connected: boolean; last_seen?: string; host?: string; version?: string; token_source?: string;
            latest_version?: string | null; outdated?: boolean;
            error?: string | null; hook?: { fetchSeen: number; xhrSeen: number; captured: number; unreadable: number } | null; balances?: { available: Record<string, number>; vault: Record<string, number> } | null }
  execution_enabled: boolean
  learn_mode: boolean
  // null = no such limit in .env (owner removed per-bet, total and daily limits, 2026-12-05)
  limits: { max_bet: number | null; budget: number | null; max_bets_per_day: number | null; currency: string; approval_above: number | null; invalid: string[] }
  spent_total: number
  bets_today: number
  budget_left: number | null
  bet_request_learned: boolean
  bet_operation: string | null
  multi_request_learned: boolean
  cashout_request_learned: boolean
  bet_list_learned: boolean
  orders_by_status: Record<string, number>
}
export type StakeOutcome = { outcome_id: string; fixture: string | null; market: string | null; name: string;
                             selection: string | null; price: number | null; active: boolean | null; seen_at: string
                             league: string | null; start_time: string | null; match_id: number | null }
export type StakeOrder = {
  id: number; created_at: string; source: string; outcome_id: string; description: string; amount: number
  currency: string; min_price: number | null; status: string; status_detail: string | null
  request_preview: Record<string, unknown> | null; stake_bet_id: string | null; placed_price: number | null
  approved_at: string | null; sent_at: string | null; finished_at: string | null
}

export type SlipTally = {
  slips: number; open: number; won: number; lost: number; staked: number; returned: number; profit: number
  in_play: number; in_play_returns: number
  /** won slips whose return waits for a next slip: how many, and the ₹ that will ride on */
  waiting_to_roll: number; waiting_amount: number; longest_chain: number
  /** flows that reached their last slip and won (winnings banked) */
  flows_banked: number
}
export type StrategyTracker = SlipTally & {
  /** which money the figures are: real on Stake (Approve or Auto) or pretend (Paper); never the two together */
  money: 'real' | 'paper'
  /** the strategy's slips in the other kind of money; null = none */
  other: SlipTally | null
  /** new flows started today */
  flows_today: number
  /** when its newest slip was made, in either kind of money */
  last_slip_at: string | null
  recent: { id: number; status: string; stake: number; price: number; step: number; at: string }[]
}
/** What the latest automation cycle did with a strategy (backend/autopilot.py latest). */
export type StrategyCheck = {
  at: string; reason: string; created: number; analysed: number | null; priced: number | null; candidates: number | null
}

export type StrategyRow = {
  id: number; name: string; kind: 'flat' | 'kelly' | 'compound' | 'fixed' | 'chain'; mode: 'paper' | 'approve' | 'auto'; enabled: boolean
  starting_bet: number | null; archived: boolean; next_ladder_stake: number | null
  /** testing tracker: money in and out, slips by result, compounding chains */
  tracker?: StrategyTracker
  /** the latest automatic check: what it found and why it did or didn't bet */
  last_check?: StrategyCheck | null
  /** value: the biggest edge (advanced rules); chance: the simple setup, the likeliest slip for the odds */
  pick_by: 'value' | 'chance'
  bet_style: 'singles' | 'multi'; target_odds: number | null
  paused_reason: string | null; model: string; bankroll_start: number; reinvest_pct: number; stake_pct: number
  kelly_fraction: number; max_stake: number; min_edge: number; min_price: number; max_price: number
  min_prob: number; max_prob: number; multi_legs: number; leg_min_edge: number | null
  markets: string[]; leagues: string[]; drawdown_stop_pct: number
  /** a flow: one slip, each win rolling onto the next, at most this many slips, then banked */
  max_slips_per_flow: number
  /** new flows it may start a day */
  max_flows_per_day: number
  bankroll: { pot: number; available: number; banked: number; open_stakes: number; profit: number;
              drawdown_pct: number; peak: number; pot_mode: 'real' | 'paper'; roi: number | null }
  bets: Record<string, number>
}
export type GrowthStep = { step: number; stake: number; returns: number; profit: number; banked: number
  next_stake: number; walk_away: number; chance_to_win_all: number }
export type Growth = {
  starting_bet: number; odds: number; reinvest_pct: number; chance: number; break_even_chance: number
  steps: GrowthStep[]; max_bet: number | null
  simulation: { bets: number; runs: number; wallet: number; chance: number; median: number; p10: number; p90: number
    mean: number; chance_up: number; chance_bust: number; median_longest_streak: number; expected_value_per_bet: number }
}
export type SlipLeg = {
  match_id: number; match: string; home: string; away: string; kickoff_at: string | null; date: string
  market: string; selection: string; pick: string; p: number; price: number; fair_price: number; edge: number
  price_source: string
}
export type SlipPreview = {
  strategy: StrategyRow; analysed: number; priced: number; candidates: number; available: number; notes: string[]
  target_window: [number, number] | null; skipped: string | null; made_at: string; target_odds: number | null
  bets: { type: 'single' | 'multi'; legs: SlipLeg[]; price: number; p: number; edge: number; stake: number; returns: number }[]
}
export type AnalysisMetric = {
  group: string; feature: string; label: string; about: string; better: string; digits: number
  home: number | null; away: number | null; favours: 'home' | 'away' | 'level' | null
  home_standing: number | null; away_standing: number | null
}
export type FormRow = { date: string; opponent: string; venue: 'H' | 'A'; score: string; result: 'W' | 'D' | 'L' }
export type Mood = 'good' | 'bad' | 'neutral'
export type PlayerStatus = 'out' | 'doubt' | 'back'
export type MatchNewsArticle = {
  id: number; published_at: string; headline: string; url: string | null; source: string; source_label: string
  kind: string; language: string | null; sentiment: number; mood: Mood | null; injury: boolean
  players: { id: number; name: string; status: PlayerStatus | null }[]
}
export type ReportedPlayer = {
  id: number; name: string; status: PlayerStatus; status_label: string; reported_at: string
  impact: number | null; position: string | null; minutes: number | null; apps: number | null; season: string | null; regular: boolean
  evidence: { headline: string; url: string | null; status: PlayerStatus; source_label: string; published_at: string }[]
}
export type MatchNewsSide = {
  team_id: number; team: string; articles: number; sources: number; kinds: Record<string, number>
  mood: number | null; mood_label: Mood | null; injury_stories: number; manager_stories: number; transfer_stories: number
  reported: ReportedPlayer[]; reported_total: number; out_n: number; out_impact: number
  latest: MatchNewsArticle[]; summary: string
}
export type MatchNews = {
  window: { from: string; to: string; availability_days: number }
  home: MatchNewsSide; away: MatchNewsSide; shared: MatchNewsArticle[]; shared_total: number
  verdict: { favours: 'home' | 'away' | 'level' | null; reasons: string[] }; players_ready: boolean
}
export type TeamPlayers = { best_xi_impact: number; top: { id: number; name: string; position: string | null; impact: number; minutes: number; goals: number; assists: number }[] } | null
export type MatchAnalysis = {
  match: { id: number; date: string; kickoff_at: string | null; status: string; home_goals: number | null; away_goals: number | null; league: string; league_name: string }
  home: { id: number; name: string }; away: { id: number; name: string }
  models: { model: string; default: boolean; p_home: number; p_draw: number; p_away: number; p_over25: number | null; p_btts: number | null; exp_home_goals: number | null; exp_away_goals: number | null }[]
  default_model: string
  markets: { market: string; selection: string; p: number | null; price: number | null; price_source: string | null; fair_price: number | null; edge: number | null }[]
  metrics: AnalysisMetric[]; tally: { home: number; away: number; level: number }; metrics_note: string | null
  form: { home: FormRow[]; away: FormRow[] }
  h2h: { date: string; home: string; away: string; score: string; winner: 'home' | 'away' | null }[]
}
export type ValueRow = {
  match_id: number; league: string; league_name: string; home: string; away: string; kickoff_at: string | null
  date: string; market: string; selection: string; p: number; price: number; fair_price: number | null
  edge: number; price_source: 'stake' | 'market_avg'; p_raw?: number; edge_raw?: number
}
export type ValueBets = { model: string; analysed: number; priced: number; lookahead_days: number; rows: ValueRow[] }
export type LedgerBet = {
  id: number; strategy: string; match: string; date: string; kickoff_at: string | null; score: string | null
  market: string; selection: string; mode: string; p_model: number; price: number; price_source: string
  edge: number; stake: number; status: string; profit: number | null; order_status: string | null
  created_at: string; settled_at: string | null
  legs: BetLegRow[]; leg_summary: Record<'won' | 'lost' | 'void' | 'open', number>
  stake_result: string | null; stake_payout: number | null; mismatch: boolean
}
export type LegStatus = 'open' | 'won' | 'lost' | 'void'
export type BetLegRow = {
  id: number; label: string; strategy: string | null; strategy_bet_id: number | null; stake_order_id: number | null
  leg_index: number; legs_total: number; mode: string; model: string | null; league: string | null
  match_id: number | null; market: string | null; selection: string | null; p_model: number | null
  p_used: number | null; price: number | null; status: LegStatus; our_result: string | null
  stake_result: string | null; stake_status: string | null; mismatch: boolean; slip_status: string | null
  score: string | null; kickoff_at: string | null; decided_at: string | null
  close_price?: number | null; clv?: number | null
}
export type ResultGroup = {
  key: string; n: number; won: number; hit_rate: number; mean_p: number; expected: number; gap: number
  z: number | null; unit_profit: number | null; roi: number | null; mean_p_corrected?: number; mean_p_used?: number
  clv_n?: number; mean_clv?: number; beat_close?: number; mean_clv_fair?: number | null
}
export type ClvTotals = { n: number; mean: number | null; beat_close: number | null; mean_fair: number | null; reference: string[] }
export type ResultsSummary = {
  source: string
  clv?: ClvTotals
  totals: { decided: number; won: number; lost: number; open: number; mismatches: number; with_model_chance: number
    hit_rate: number | null; mean_p: number | null; mean_p_corrected: number | null }
  groups: Partial<Record<'model' | 'strategy' | 'market' | 'league' | 'price_band' | 'prob_band' | 'mode', ResultGroup[]>>
  slips: { strategy: string; money: 'real' | 'paper'; slips: number; open: number; won: number; lost: number; void: number
    staked: number; profit: number; roi: number | null; mismatch: number }[]
}
export type PickScores = {
  n: number; hit_rate: number; mean_p: number; mean_p_corrected: number; logloss_raw: number; logloss_corrected: number
  brier_raw: number; brier_corrected: number; priced: number; profit_raw: number; kept: number; profit_kept: number
}
export type MapParams = { a: number; b: number; n: number }
export type PickCalibration = {
  active?: boolean; n_picks?: number; n_unique?: number; fitted_at?: string; sources?: Record<string, number>
  pooled?: MapParams; markets?: Record<string, MapParams>; models?: Record<string, Record<string, MapParams>>
  leagues?: Record<string, { u: number; n: number }>
  cv?: { overall: PickScores; models: Record<string, PickScores>; markets: Record<string, PickScores> } | null
  check?: {
    passed: boolean; why?: string; method?: string; n_live: number; n_backtest: number
    logloss_raw?: number; logloss_corrected?: number; gain?: number
  }
  settings: { enabled: boolean; apply_to_strategies: boolean; min_picks: number }
  value_min_edge: number
  temperatures: Record<string, { temperature: number; n: number; active: boolean }>
}
export type Exposure = {
  real: { bets: number; stake: number; potential_payout: number; cashout_value: number }
  pending_orders: { count: number; stake: number; potential_payout: number }
  paper: { bets: number; stake: number; potential_payout: number }
}
export type StakeBetLeg = { fixture: string | null; selection: string | null; market: string | null
  odds_at_bet: number | null; current_odds: number | null; status: string | null; open: boolean }
export type StakeBetRow = { id: string; status: string | null; open: boolean; amount: number; currency: string | null
  title: string; legs: StakeBetLeg[]; placed_at: string | null; potential_payout: number | null
  cashout_available: boolean; cashout_reason: string | null; cashout_estimate: number | null }
type WonLost = Partial<Record<'won' | 'lost' | 'open' | 'void', number>>

/** Where final scores and settled bets go (backend/evaluation/learning.py). */
export type Learning = {
  results: { finished: number; last_result: string | null }
  predictions: { last_refresh: string | null; new_results: number | null; every_hours: number
    after_new_results: number; gap_minutes: number }
  training: { last_run: number | null; finished_at: string | null; results_since: number | null
    every_days: number; after_new_results: number; next_by: string | null; waits_for: string | null }
  correction: { active: boolean; fitted_at: string | null; live_picks: number; bet_legs: number
    forward_picks: number; backtest_picks: number; live_weight: number; gain: number | null
    by_source: Record<string, { name: string; n: number; gain: number | null }> }
  bets: { legs: { real: WonLost; paper: WonLost }; slips: { real: WonLost; paper: WonLost } }
}

export type Automation = {
  started_at?: string; next_cycle_at?: string
  last_cycle?: { at: string; settled: number; strategies: Record<string, { created?: number; skipped?: string }> }
  last_refresh?: { at: string; fixtures: number; predicted: Record<string, number> }
  last_error?: { at: string; error: string } | null
}

export type CollectorProvider = {
  name: string; label: string; plan: string; collects: string; signup_url: string | null
  needs_key: boolean; key_env: string | null; configured: boolean; plan_daily_limit: number | null
  enabled: boolean; daily_budget: number; used_today: number; errors_today: number; remaining_reported: number | null
  counts_credits?: boolean; allowance_today?: number | null
  queue: Partial<Record<'pending' | 'done' | 'failed' | 'unavailable', number>>
  on_hold: { kind: string; label: string; pending: number }[]
  paused_until: string | null; reason: string | null; last_at: string | null; last_task: string | null
  recent: { label: string; status: string; items: number | null; error: string | null; done_at: string }[]
  health?: { state: 'off' | 'working' | 'idle' | 'paused' | 'failing' | 'stalled'; text: string }
}
export type CollectorLoop = { started_at: string | null; last_pass_at: string | null; last_error: string | null; last_error_at: string | null }
export type AfCoverageSeason = {
  league: string; season: number; label: string
  fixtures?: number; finished?: number; mapped?: number; team_stats?: number; xg?: number; players?: number
  ratings?: number; lineups?: number; player_rows?: number; injury_entries?: number; injury_fixtures?: number
  ours_finished?: number; ours_with_fixture?: number
  provider?: { team_stats: boolean; player_stats: boolean; lineups: boolean; injuries: boolean
    standings?: boolean; players?: boolean; top_scorers?: boolean }
  clubs?: { clubs: number; coaches: number; squads: number; transfers: number }
  // Rows in the af_* tables (standings, team season stats, player season stats, players, top lists of 4).
  data?: { standings?: number; team_seasons?: number; player_seasons?: number; players?: number; leaders?: number }
  // The collector's requests per league-season endpoint.
  requests?: Record<string, { done: number; waiting: number; not_available: number }>
}
export type AfQueueKind = { kind: string; label: string; done: number; waiting: number; failed: number; not_available: number }
export type AfCoverage = {
  checked_at: string
  leagues: { code: string; name: string; tier: number }[]
  seasons: AfCoverageSeason[]
  totals: { player_rows: number; players: number; answers: number; sidelined: number; squad_players: number
    clubs: number; venues: number; coaches: number; coach_spells: number; trophies: number; player_seasons: number
    headtohead: number; predictions: number }
  queue: AfQueueKind[]
  collection: { budget_today?: number; paid_plan?: boolean; waiting?: number; days_left?: number | null; pro_ends?: string; plan?: string }
  issues: {
    unmapped_teams: { id: number; name: string; leagues: string; matches: number; first: string; last: string }[]
    provider_teams_not_mapped: { provider_entity_id: string; provider_label: string; status: string; seen_in: string | null }[]
    split_teams: { drop_id: number; keep_id: number; votes: number; drop_name: string; keep_name: string }[]
    matches_mapped_twice: number; teams_mapped_twice: number
  }
}
export type Collector = { enabled: boolean; providers: CollectorProvider[]; loop?: CollectorLoop }
export type ScraperJob = { job: string; label: string; every_minutes: number; last_at: string | null; status: string | null
  items: number | null; refused: number; state: 'off' | 'ok' | 'running' | 'late' | 'failed'; text: string
  /** RSS feeds with no new story for news.feed_silent_days (only on the RSS job). */
  silent_feeds?: { feed: string; label: string; last_item_at: string | null }[] }
export type ScraperAuto = { enabled: boolean; last_action: { at: string; action: string } | null
  health?: { state: 'off' | 'ok' | 'late' | 'failed'; jobs: ScraperJob[] } }

export type PlayerRow = {
  id: number; name: string; team_id: number | null; team: string | null; league: string | null; position: string | null
  season: string; apps: number; starts: number; minutes: number; goals: number; assists: number
  impact: number; on_gd90: number | null; off_gd90: number | null; last_played: string; current: boolean
  career_minutes: number; current_team_id: number | null; current_team: string | null; current_league: string | null
  club_source: 'lineups' | 'squad list' | 'lineups + squad list' | null
}
export type Squad = {
  team_id: number; team: string; league: string | null; season: string; squad: PlayerRow[]
  best_xi: (PlayerRow & { slot: string })[]; best_xi_impact: number; note: string
}

export type NewsArticleRow = {
  id: number; source: string; source_label: string; league: string | null; published_at: string; headline: string; summary: string | null; url: string | null
  sentiment: number; injury: boolean
  signals: { positive: string[]; negative: string[]; injury_terms: string[]; manager: boolean; form: boolean; transfer: boolean; language?: string }
  teams: { id: number; name: string }[]; players: { id: number; name: string; status?: 'out' | 'doubt' | 'back' | null }[]
}
export type NewsTeamMood = { team_id: number; team: string; league: string | null; weight: number; sentiment: number | null; injury_stories: number; articles: number; sources: number }
export type NewsSource = {
  source: string; label: string; language: string | null; kind: string | null; team: string | null
  country: string | null; league: string | null
  articles: number; recent: number; linked_recent: number; latest: string | null; configured: boolean
}

export type ForwardRule = { bets: number; open: number; won: number; priced: number; profit: number; roi: number | null; cumulative: { t: string; profit: number }[] }
export type ForwardModel = {
  model: string; predictions: number; open: number; settled: number; logloss: number | null; accuracy: number | null
  by_league: { league: string; n: number; logloss: number; accuracy: number }[]
  rules: Record<string, ForwardRule>
  rolling: { t: string; logloss: number; accuracy: number }[]
  calibration: { bucket: string; predicted: number; observed: number; count: number }[]
  correction: { temperature: number; n: number; n_test?: number; logloss_before: number | null; logloss_after: number | null; active: boolean
    fitted?: number; interval?: [number, number]
    markets?: Partial<Record<'ou25' | 'btts', { temperature: number; n: number; active: boolean; interval?: [number, number] }>> } | null
  logloss_market_matches: number | null
}
export type ForwardPredictionRow = {
  id: number; model: string; league: string; kickoff_at: string; home: string; away: string
  p_home: number; p_draw: number; p_away: number; locked: boolean; score: string | null; outcome: string | null
  correct: boolean | null; logloss: number | null
  bets: { rule: string; market: string; selection: string; price: number | null; status: string; profit: number | null }[]
}

export type TrainingScore = { n: number; logloss_1x2: number; accuracy_1x2: number; ou25_logloss?: number | null; btts_logloss?: number | null }
export type TrainingLeague = {
  choice: 'global' | 'league'; global: number | null; league: number | null; n: number
  difference?: Interval | null  // global - league per match (model review ML 7): the league model only when clearly > 0
}
export type TrainingRun = {
  id: number
  models: string[]
  args: { first_test_season?: number; feature_groups?: Record<string, boolean> }
  status: 'queued' | 'running' | 'finished' | 'failed' | 'stopped'
  device: string | null
  message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  progress: {
    model?: string; stage?: string; message?: string; task?: string
    fold?: number; folds?: number; season?: number; step?: number; steps?: number
    train_loss?: number; val_loss?: number
    curve?: [number, number, number][]
  }
  results: {
    data?: { matches: number; training_rows: number; features: number; upcoming: number }
    ml_ensemble?: {
      variants: Record<string, TrainingScore>
      // model review ML 6: the families kept, and how much each lifts the ensemble (log loss, on the same matches)
      members?: string[]; variant?: string; membership?: Record<string, { gain: Interval | null; kept: boolean }>
    }
    feature_selection?: { baseline: number; first_season: number; holdout_from?: number | null; min_coverage?: number; markets?: string[]; baseline_markets?: Record<string, number>
      // 2026-12-10: tested with the live ensemble's families; forward selection of groups that help together
      families?: string[]
      stepwise?: { on_top_of: string[]; tried: Record<string, number>; added: string; gain: number; together_gain: number; together_interval: Interval; clears: boolean }[]
      stepwise_kept?: string[]
      groups: Record<string, { logloss: number | null; gain: number | null; kept: boolean; coverage?: number; why?: string; report_only?: boolean
        gain_interval?: Interval; verdict?: boolean; added_with?: string[]; together_gain?: number
        markets?: Record<string, { logloss: number; gain: number }> }> }
    tuning?: TuningReport
  } & Record<string, {
    variants?: Record<string, TrainingScore>
    leagues?: Record<string, TrainingLeague>
    fits?: { stage: string; season: number | null; task: string; steps: number; best_step: number; best_val_loss: number }[]
    live_predictions?: number
    seconds?: number
  } | undefined>
}
// Automatic tuning of the model settings (backend/models/tuning.py).
export type TuningTry = {
  values: Record<string, number>; search_loss: number; seconds: number; current: boolean
  confirm_loss?: number; gain?: number; gain_interval?: Interval
}
export type TuningFamily = {
  skipped?: string; search_seasons?: number[]; confirm_seasons?: number[]; current?: Record<string, number>
  current_confirm_loss?: number; tries?: TuningTry[]; checked?: TuningTry[]; winner?: TuningTry | null
  adopted?: boolean; why?: string; seeds?: number; seconds?: number
}
export type TuningReport = { ran: boolean; why: string; last?: string | null; families?: Record<string, TuningFamily> }
export type TrainingInfo = {
  gpu: string | null
  default_first_test_season: number | null
  default_feature_groups: Record<string, boolean>
  feature_groups: { name: string; label: string; about: string }[]
  auto_select: boolean
  libraries: { xgboost: boolean; torch: boolean }
  models: { name: string; label: string; description: string; saved: boolean }[]
  tuning: {
    enabled: boolean; every_days: number; last: string | null; groups: string[] | null
    families: Record<string, {
      result: { adopted: boolean; gain: number | null } | null
      settings: { key: string; value: number; default: number; source: 'tuned' | 'default' | 'yours' }[]
    }>
  }
}

export type LogEvent = {
  id: number
  at: string
  level: 'debug' | 'info' | 'warning' | 'error' | 'critical'
  level_no: number
  component: string
  message: string
  logger: string | null
  process: string | null
  pid: number | null
  run_id: number | null
  order_id: number | null
  match_id: number | null
  bet_id: number | null
  context: Record<string, unknown> | null
  exception: string | null
}
export type LogFilter = { level: string; component: string; since: string; q: string; regex: boolean; errors: boolean }
export type LogProblem = { level: 'error' | 'warning' | 'info'; what: string; detail: string; run_id?: number; order_id?: number }
export type LogSummary = {
  hours: number
  now: string
  last_cycle_at: string | null
  stall_minutes: number
  components: { component: string; errors: number; warnings: number; events: number; last_error_at: string | null; last_error: string | null }[]
  steps: { step: string; component: string; last_ok: string | null; last_failed: string | null; last_error: string | null }[]
  problems: LogProblem[]
}

/**
 * The API's error as one readable line. FastAPI sends `detail` as text for our own errors, and as a list of
 * `{loc, msg}` for a request that fails validation (HTTP 422), which used to show as "[object Object]".
 */
export function errorText(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d: { loc?: unknown[]; msg?: string }) => {
      const where = (d.loc ?? []).filter((part) => part !== 'body' && part !== 'query' && part !== 'path').join(' → ')
      return where ? `${where}: ${d.msg ?? 'not valid'}` : d.msg ?? 'not valid'
    }).join('; ')
  }
  return detail == null ? fallback : JSON.stringify(detail)
}

// Performance report (backend/evaluation/performance.py): live predictions and bets only, every figure with an interval.
export type PerfInterval = { n: number; mean: number | null; low: number | null; high: number | null; clear: boolean; sd?: number | null }
// A set of ranges checked together: each is widened to z (from plain_z) so luck across `groups` doesn't look clear.
export type PerfFamily = { groups: number; z: number; plain_z: number }
export type PerfSplit = { rows: PerfBets[]; family: PerfFamily }
export type PerfBets = {
  n: number; staked?: number; profit?: number; roi?: PerfInterval; claimed_roi?: number | null; won?: number
  hit_rate?: number; hit_low?: number | null; hit_high?: number | null; said?: number | null; hit_z?: number | null
  mean_price?: number | null; needed?: number | null; key?: string; enough?: boolean
  at_close?: PerfInterval  // what the bets were worth at the closing price, its margin removed (those that have one)
}
export type PerfMarket = {
  logloss: number | null; low: number | null; high: number | null; n: number; backtest: number | null
  vs_backtest: 'worse' | 'better' | 'in_line' | null; vs_market?: PerfInterval; market_logloss?: number | null; needed?: number | null
}
export type PerfModel = { model: string; matches: number; accuracy: number | null; markets: Record<'1x2' | 'ou25' | 'btts', PerfMarket>; rules: Record<string, PerfBets> }
export type PerfCalibration = { n: number; error: number | null; clear_bins: number; family?: PerfFamily
  bins: { bucket: string; n: number; said: number; happened: number; low: number | null; high: number | null; clear: boolean }[] }
export type PerfState = 'better' | 'worse' | 'unclear' | null
export type PerformanceReport = {
  primary: string; backtest_run: number | null; settled_matches: number; first_match?: string; last_match?: string
  priced_matches?: Record<string, number>; detect?: { logloss: number; roi: number }
  models: PerfModel[]
  models_family?: PerfFamily
  calibration?: Record<'1x2' | 'ou25' | 'btts', PerfCalibration>
  value_bets?: { all: PerfBets } & Record<'market' | 'league' | 'edge_band' | 'price_band', PerfSplit>
  weekly?: { week: string; matches: number; logloss?: number | null; market_logloss?: number | null; gap?: number | null; value_bets?: number; value_profit?: number; value_cumulative: number }[]
  leagues?: { league: string; matches: number; logloss: number | null; vs_market: PerfInterval; enough: boolean }[]
  leagues_family?: PerfFamily
  slips?: Partial<Record<'real' | 'paper', { all: PerfBets; strategies: PerfSplit }>>
  agreement?: PerfSplit  // picks every model agreed on ("agreed") against picks one of them disputed ("disputed")
  value_kinds?: PerfSplit  // picks by their value: after the correction ("corrected"), only by the own chance ("own"), "none"
  verdict?: {
    matches: number
    vs_market_1x2?: { state: PerfState; gap: number | null; needed: number | null; n: number | null }
    vs_market_ou25?: { state: PerfState; gap: number | null; needed: number | null; n: number | null }
    vs_backtest: Record<string, 'worse' | 'better' | 'in_line' | null>
    value_roi?: { state: PerfState; roi: number | null; low: number | null; high: number | null; claimed: number | null; n: number; needed: number | null }
    at_close?: { state: PerfState; mean: number | null; low: number | null; high: number | null; n: number; needed: number | null; beat_close: number | null }
    calibration: { error: number | null; clear_bins: number | null; bins: number }
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init)
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(errorText(body?.detail, `${path} → HTTP ${response.status}`))
  }
  return response.json() as Promise<T>
}

const patch = <T>(path: string, body: unknown) =>
  request<T>(path, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Requested-By': 'sportsanalyzer' },
    body: JSON.stringify(body),
  })

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-By': 'sportsanalyzer' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })

export type ResultsStatus = {
  recent_by_source: Record<string, number>
  waiting_for_result: number
  espn_last?: { at: string } & Record<string, number | string>
  fdcuk_at?: string
  stake_last?: { at: string; outcome: string; match_status?: string; fixture_status?: string }
  stake_counts?: Record<string, number>
}

export type AutopilotLeg = {
  match_id: number; market: string; selection: string; p: number; price: number; price_source: string
  match: string; pick: string; kickoff_at: string | null; score: string | null
  status?: LegStatus; our_result?: string | null; stake_result?: string | null; mismatch?: boolean
}
export type AutopilotDecision = {
  type: 'multi' | 'single'; legs: AutopilotLeg[]; price: number; p: number; edge: number; stake: number
  order_id: number | null; order_status?: string | null; result: string
}
export type AutopilotStrategy = {
  id: number; name: string; mode: string; enabled: boolean; model: string | null
  analysed: number | null; priced: number | null; candidates: number | null; created: number
  reason: string; decisions: AutopilotDecision[]
}
export type AutopilotOrder = {
  id: number; created_at: string; source: string; strategy: string | null; kind: string; description: string
  amount: number; currency: string; status: string; status_detail: string | null; price: number | null
  legs: AutopilotLeg[] | null; bet_status: string | null; profit: number | null
  stake_result: string | null; stake_payout: number | null; mismatch: boolean
}
export type AutopilotView = {
  log: { at: string; trigger: string; settled: number; strategies: AutopilotStrategy[] }[]
  orders: AutopilotOrder[]
  next_cycle_at: string | null
}

export type LiveSelection = {
  market: '1x2' | 'ou25' | 'btts'; selection: string; p_raw: number | null; p: number | null; price: number | null
  implied: number | null; edge: number | null; verdict: 'value' | 'no value' | null; very_sure: boolean
  raw_edge?: number | null; history?: EdgeBand | null
  price_source?: 'stake' | 'market_avg' | null; sharp?: number | null; fair?: number | null
  market_avg?: number | null; best?: number | null; ref_at?: string | null
}
export type EdgeBand = { lo: number; hi: number; n: number; mean_p: number | null; hit: number | null; roi: number | null }
export type LiveModel = {
  model: string; default: boolean; p_home: number | null; p_draw: number | null; p_away: number | null
  p_over25: number | null; p_btts: number | null; exp_home_goals: number | null; exp_away_goals: number | null
}
export type LiveMatch = {
  id: number; kickoff: string | null; league: string; league_name: string; home: string; away: string; stake_name: string
  models: LiveModel[]; selections: LiveSelection[]; best: LiveSelection | null
  decisions: { strategy: string; mode: string; market: string; selection: string }[]
  patterns: LiveMatchPatterns | null
}
export type PatternProbs = { p_home: number; p_draw: number; p_away: number; p_over25: number; p_btts: number }
export type LivePatternItem = {
  key: string; id: number | null; text: string; status: string | null; market: PatternMarket; selection: string
  weight: number; effect: number; applied: boolean
}
export type LiveMatchPatterns = { raw: PatternProbs; corrected: PatternProbs; adopted: PatternMarket[]; items: LivePatternItem[] }

export type PatternMarket = '1x2' | 'ou25' | 'btts'
export type PatternStats = { n: number; rate: number; mean_p: number; gap: number; z: number; pvalue: number; q?: number; ll_gain?: number }
export type PatternRow = {
  id: number; key: string; market: PatternMarket; selection: string; labels: string[]; text: string
  status: 'confirmed' | 'candidate' | 'faded' | 'dropped'; times_found: number; times_confirmed: number
  first_found_at: string | null; first_confirmed_at: string | null; last_seen_at: string | null
  latest: { discovery?: PatternStats; confirmation?: PatternStats; shift?: number }
  in_corrector: boolean; acted_on: boolean; weight: number | null; columns: string[]
}
export type PatternMarketEval = {
  n: number; logloss_raw: number; logloss_corrected: number; gain: number; ece_raw: number; ece_corrected: number
  seasons_better: number; seasons: number
}
export type PatternRunRow = {
  id: number; status: string; trigger: string; training_run_id: number | null; model: string
  created_at: string; started_at: string | null; finished_at: string | null; message: string | null
  summary: {
    matches?: number; forward?: number; seasons?: number[]; discovery_seasons?: number[]; confirm_seasons?: number[]
    tests?: number; found?: number; confirmed?: number; faded?: number; adopted?: PatternMarket[]
    confirmed_by_market?: Record<PatternMarket, number>
  }
  evaluation: { markets?: Partial<Record<PatternMarket, PatternMarketEval>>; seasons?: { season: number; n: number; markets: Record<PatternMarket, { raw: number; corrected: number }> }[] }
  decision: Partial<Record<PatternMarket, { adopt: boolean; why: string }>>
  corrector_patterns: Partial<Record<PatternMarket, number>>
}
export type PatternProposal = {
  group: string; patterns: string[]; columns: string[]; first_proposed_at: string; tested_in_run: number | null
  result: { logloss: number | null; gain: number | null; kept: boolean; why: string } | null
}
export type PatternsView = {
  model: string
  settings: Record<string, unknown> & { confirm_seasons: number; min_matches: number; fdr: number; eval_seasons: number; adopt: { min_gain: number } }
  latest: PatternRunRow | null; active: PatternRunRow | null; runs: PatternRunRow[]; patterns: PatternRow[]
  counts: Record<string, number>; proposals: PatternProposal[]
  live: { at: string | null; run_id: number | null; adopted: PatternMarket[]; matches: number; with_patterns: number }
}
export type LiveSource = { key: string; label: string; source: string; count: number; unit: string; feeds: string }
export type LiveView = {
  at: string; default_model: string; value_edge: number
  correction: { active: boolean; picks: number; pooled: { a: number; b: number; n: number } | null }
  sure_mode: { wallet: number; above: number; min_chance: number; min_edge: number; blocked: string | null } | null
  sources: LiveSource[]
  models: {
    default: string; scores: { model: string; logloss: number }[]; market_logloss: number | null
    training_run: { id: number; finished_at: string | null; data: Record<string, unknown> | null } | null
    groups: { name: string; label: string; on: boolean }[]
  }
  matches: LiveMatch[]
  edge_reality?: { model: string; bands: EdgeBand[]; n_matches: number; computed_at: string | null; any_profitable: boolean } | null
}
export type LiveInput = {
  feature: string; label: string; side: 'home' | 'away' | null; kind: string; value: number | null
  home: number; draw: number; away: number; over25: number; btts: number
}
export type LiveExplain = {
  match_id: number; model: string; variant: 'global' | 'league'; groups_off: string[]; inputs_total: number; inputs_known: number
  kinds: { kind: string; share: number; home_away: number; draw: number; goals: number; btts: number }[]
  top_1x2: LiveInput[]; top_goals: LiveInput[]; top_btts: LiveInput[]
}

// Bet slips page (GET /api/slips)
export type SlipStakeGroup = {
  key: 'simulated' | 'other_sport' | 'untracked' | 'unlinked'; label: string; why: string; count: number
  examples: { name: string; tournament: string | null; country: string | null; detail: string | null }[]
}
export type SlipStake = {
  captured: number; groups: SlipStakeGroup[]; real_in_our_leagues: number; linked: number; linked_matches: number
  untracked_tournaments: { country: string | null; tournament: string | null; count: number }[]
  prices: {
    outcomes: number; open: number; newest_minutes: number | null; median_minutes: number | null; oldest_minutes: number | null
    fresh_real: number; fresh_paper: number; real_limit_minutes: number; paper_limit_minutes: number
    markets: Record<string, number>; last_refresh: { started_at?: string; at: string | null; asked?: number; answers?: number; fixtures: number; outcomes: number } | null
  }
}
export type SlipReason = { label: string; side: 'home' | 'away' | null; kind: string; value: number | null; push: number }
export type SlipRow = {
  match_id: number; home: string; away: string; match: string; league: string; league_name: string
  kickoff_at: string | null; date: string; stake_name: string | null
  market: '1x2' | 'ou25' | 'btts'; selection: string; pick: string; price: number; price_source: 'stake' | 'market_avg'
  price_age_minutes: number | null; implied: number; p_raw: number; p: number; edge: number; edge_raw: number; fair_price: number | null
}
export type SlipLegView = SlipRow & {
  checks: string[]
  reasons: { model?: string; variant?: string; for?: SlipReason[]; against?: SlipReason[]; error?: string } | null
}
export type SlipBet = {
  type: 'single' | 'multi'; legs: SlipLegView[]; price: number; p: number; p_raw: number; edge: number
  stake: number; returns: number; expected_profit: number
}
export type SlipFunnelStage = { key: string; label: string; count: number; note: string | null }
export type SlipStrategy = {
  id: number; name: string; enabled: boolean; mode: 'paper' | 'approve' | 'auto'; real: boolean; archived: boolean
  paused: string | null; bet_style: 'singles' | 'multi'; kind: string; model: string; what_happens: string
  rules: {
    leg_edge: number; own_floor: number | null; fewest_legs: number  // own_floor: value by the model's own chance is enough
    min_edge: number; min_prob: number; max_prob: number; min_price: number; max_price: number
    markets: string[]; leagues: string[]; max_slips_per_flow: number; max_flows_per_day: number
    flow_step: number | null; multi_legs: number; target_odds: number | null
    target_window: [number, number] | null; stake_pct: number; kelly_fraction: number; starting_bet: number | null
    reinvest_pct: number; max_stake: number; pick_by: 'value' | 'chance'; value_rule?: boolean
  }
  available: number; wallet: number | null; ladder_stake: number | null; analysed: number; candidates: number
  funnel: SlipFunnelStage[]; selections: { key: string; label: string; count: number }[]
  market_avg: { matches: number; candidates: number; chosen: number }
  bets: SlipBet[]; notes: string[]; skipped: string | null
  sure_mode: { wallet: number; above: number; min_chance: number; min_edge: number; blocked: string | null } | null
  rejected_prices: Record<string, number>
  near_misses: (SlipRow & { reason: string })[]
}
export type SlipHistory = {
  id: number; strategy: string; mode: string; type: 'single' | 'multi'; price: number; p: number; edge: number; stake: number
  status: string; profit: number | null; order_status: string | null; stake_result: string | null; stake_payout: number | null
  created_at: string; settled_at: string | null
  legs: { match_id: number; match: string | null; league: string | null; pick: string; price: number | null; p: number | null
    p_raw: number | null; price_source: string | null; status: string; score: string | null; stake_result: string | null; mismatch: boolean | null }[]
}
export type SlipsView = {
  at: string; stake: SlipStake; strategies: SlipStrategy[]; history: SlipHistory[]; execution_on: boolean
  correction: { active: boolean; picks: number }; tracked_leagues: { code: string; name: string }[]; window_days: number
}

// --------------------------------------------------------------------------- Approvals page (GET /api/approvals)

export type ApprovalLeg = {
  match: string; pick: string; price: number | null; price_now: number | null; p: number | null
  kickoff_at: string | null; seen_at: string | null
}
export type ApprovalItem = {
  id: number; created_at: string; status: string; status_detail: string | null; kind: string; amount: number
  description: string; strategy: string | null; strategy_mode: string | null; flow: number | null; flow_step: number | null
  max_slips: number | null; price: number | null; legs: ApprovalLeg[]; chance: number | null; above_limit: boolean
  decide_by: string | null
  // only while it waits: at Stake's price now, with what would stop it from going out
  price_now?: number | null; pays?: number | null; value?: number | null; problems?: string[]; can_go_later?: boolean
}
export type ApprovalsView = {
  generated_at: string; waiting: ApprovalItem[]; on_the_way: ApprovalItem[]; approval_above: number | null
  approve_mode_strategies: string[]; execution_enabled: boolean; wallet: { available: number | null; fresh: boolean }
  minutes_before_kickoff: number
}

/** The Notifications page. done_at: what it was about has passed, so it no longer needs you. */
export type AppNotification = {
  id: number; kind: string; title: string; body: string; page: string; at: string; read_at: string | null; done_at: string | null
}
export type NotificationsView = { unread: number; items: AppNotification[] }

// --------------------------------------------------------------------------- Flows page (GET /api/flows)

export type FlowCheck = { name: 'stake' | 'odds' | 'payout' | 'result' | 'roll'; status: 'ok' | 'wait' | 'note' | 'bad'; detail: string }
export type FlowLeg = {
  label: string; market: string | null; selection: string | null; price: number | null; status: string
  our_result: string | null; stake_result: string | null; mismatch: boolean; kickoff_at: string | null; score: string | null
}
export type FlowRoll = {
  returned: number; profit: number; rolled: number; kept: number; expected: number
  reinvest_pct: number | null; recorded: boolean; check: FlowCheck
}
export type FlowSlip = {
  id: number; step: number; status: 'open' | 'won' | 'lost' | 'void'; stake: number; price: number
  stake_odds: number | null; profit: number | null; returned: number | null; stake_result: string | null
  stake_payout: number | null; stake_bet_id: string | null; created_at: string; settled_at: string | null
  legs: FlowLeg[]; checks: FlowCheck[]; roll: FlowRoll | null
}
export type FlowState = 'ongoing' | 'lost' | 'cashed'
export type FlowMoney = 'real' | 'paper'
export type FlowStrategy = { name: string; reinvest_pct: number; max_slips_per_flow: number; mode: string; enabled: boolean; archived: boolean }
export type Flow = {
  id: number; strategy: string | null; strategy_id: number; money: FlowMoney; reinvest_pct: number; max_slips: number
  state: FlowState; phase: 'open' | 'waiting_payout' | 'waiting_slip' | 'lost' | 'banked' | 'cashed_out' | 'refunded'
  steps: number; started_at: string; ended_at: string | null; start_stake: number; kept: number
  at_stake: number; if_wins: number | null; if_wins_rolls: number | null; if_wins_keeps: number | null; final_slip: boolean
  paid: number; staked: number; ready: number | null; will_roll: number | null; will_keep: number | null
  waiting: { position: number | null; ahead: { id: number; real: boolean }[]; reason: string | null } | null
  wallet_change: number; checks: Record<FlowCheck['status'], number>; slips: FlowSlip[]
}
export type FlowsView = {
  generated_at: string; money: FlowMoney; not_on_stake: number; payout_fallback_days: number
  strategies: Record<string, FlowStrategy>
  summary: {
    flows: number; ongoing: number; lost: number; cashed: number; wallet_change: number; paid: number; staked: number
    waiting: number; kept: number; in_play: number
    if_all_win: number; ready: number; longest: number; checks: Record<FlowCheck['status'], number>
  }
  flows: Flow[]
}

export const api = {
  health: () => request<Health>('/api/health'),
  providers: () => request<Provider[]>('/api/providers'),
  summary: () => request<Summary>('/api/summary'),
  competitions: () => request<Competition[]>('/api/competitions'),
  matches: (league: string, season: number, limit = 50, offset = 0) =>
    request<{ total: number; items: MatchRow[] }>(
      `/api/matches?league=${league}&season=${season}&limit=${limit}&offset=${offset}`,
    ),
  models: () => request<ModelSummary[]>('/api/models'),
  modelsCompare: () => request<ModelComparison>('/api/models/compare'),
  scraperRuns: () => request<ScrapeRun[]>('/api/scraper/runs'),
  scraperTotals: () => request<ScraperTotals>('/api/scraper/totals'),
  scraperItems: (runId: number | null, type: string, limit = 50) =>
    request<{ total: number; items: ScrapedItemRow[] }>(
      `/api/scraper/items?limit=${limit}${runId ? `&run_id=${runId}` : ''}${type ? `&item_type=${type}` : ''}`,
    ),
  scraperItem: (id: number) => request<{ id: number; type: string; key: string; url: string; data: unknown }>(`/api/scraper/items/${id}`),
  scraperLog: (runId: number) => request<{ lines: string[] }>(`/api/scraper/runs/${runId}/log`),
  startScrape: (body: { spider: string; leagues: string[]; date_from: string; date_to: string; refetch: boolean }) =>
    post<{ id: number }>('/api/scraper/runs', body),
  stopScrape: (id: number) => post(`/api/scraper/runs/${id}/stop`),
  scraperAuto: () => request<ScraperAuto>('/api/scraper/auto'),
  setScraperAuto: (enabled: boolean) => patch<{ enabled: boolean }>('/api/scraper/auto', { enabled }),
  collector: () => request<Collector>('/api/collector'),
  setCollector: (body: { enabled?: boolean; providers?: Record<string, { enabled?: boolean; daily_budget?: number }> }) =>
    patch<Collector>('/api/collector', body),
  retryCollector: (name: string) => post(`/api/collector/providers/${name}/retry-failed`),
  afCoverage: (fresh = false) => request<AfCoverage>(`/api/collector/api-football/coverage${fresh ? '?fresh=true' : ''}`),
  players: (params: { league?: string; team_id?: number; q?: string; season?: string; min_minutes?: number; current?: boolean; scope?: string }) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]))
    return request<{ total: number; players: PlayerRow[]; rated_players: number; seasons: string[]; season: string | null; min_minutes: number }>(`/api/players?${qs}`)
  },
  playerTeams: (league?: string, scope?: string) => request<{ team_id: number; team: string; league: string | null; tier: number | null; players: number }[]>(`/api/players/teams?${new URLSearchParams({ ...(league ? { league } : {}), ...(scope ? { scope } : {}) })}`),
  squad: (teamId: number) => request<Squad>(`/api/players/teams/${teamId}`),
  newsTeams: (league?: string, scope?: string) =>
    request<{ days: number; teams: NewsTeamMood[]; total_articles: number; collecting_since: string | null }>(`/api/news/teams?${new URLSearchParams({ ...(league ? { league } : {}), ...(scope ? { scope } : {}) })}`),
  newsSources: () => request<{ days: number; sources: NewsSource[]; kinds: Record<string, string> }>('/api/news/sources'),
  newsArticles: (params: { league?: string; team_id?: number; injury?: boolean; source?: string; scope?: string }) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]))
    return request<NewsArticleRow[]>(`/api/news/articles?${qs}`)
  },
  settings: () => request<{ effective: Record<string, unknown>; defaults: Record<string, unknown>; overrides: Record<string, unknown>; restart_sections: string[]; restart_keys?: string[]; read_only: string[] }>('/api/settings'),
  saveSettings: (values: Record<string, unknown>) =>
    patch<{ effective: Record<string, unknown>; defaults: Record<string, unknown>; overrides: Record<string, unknown>; restart_sections: string[]; restart_keys?: string[]; read_only: string[] }>('/api/settings', { values }),
  resetSettings: (section: string) =>
    post<{ effective: Record<string, unknown>; defaults: Record<string, unknown>; overrides: Record<string, unknown>; restart_sections: string[]; restart_keys?: string[]; read_only: string[] }>(`/api/settings/reset?section=${encodeURIComponent(section)}`),
  performanceReport: () => request<PerformanceReport>('/api/performance/report'),
  forwardSummary: () => request<{ models: ForwardModel[]; market: { logloss: number; n: number } | null; calibration_min_matches: number; min_bets_for_roi: number; first_prediction: string | null }>('/api/forward/summary'),
  forwardPredictions: (model: string, status: 'open' | 'settled') =>
    request<ForwardPredictionRow[]>(`/api/forward/predictions?model=${encodeURIComponent(model)}&status=${status}`),
  trainingInfo: () => request<TrainingInfo>('/api/training/info'),
  trainingRuns: () => request<TrainingRun[]>('/api/training/runs'),
  trainingRun: (id: number) => request<TrainingRun>(`/api/training/runs/${id}`),
  trainingLog: (id: number) => request<{ lines: string[] }>(`/api/training/runs/${id}/log`),
  startTraining: (body: { models: string[]; first_test_season: number | null; feature_groups: Record<string, boolean>; auto_select: boolean; tune: boolean }) => post<{ id: number }>('/api/training/runs', body),
  stopTraining: (id: number) => post(`/api/training/runs/${id}/stop`),
  stakeStatus: () => request<StakeStatus>('/api/stake/status'),
  stakeSettings: (body: { execution_enabled?: boolean; learn_mode?: boolean }) => post('/api/stake/settings', body),
  stakeOutcomes: (q: string, mainMarkets = true) =>
    request<StakeOutcome[]>(`/api/stake/outcomes?q=${encodeURIComponent(q)}&main_markets=${mainMarkets}`),
  stakeOrders: () => request<StakeOrder[]>('/api/stake/orders'),
  stakeCreateOrder: (outcome_id: string, amount: number) => post<StakeOrder>('/api/stake/orders', { outcome_id, amount }),
  approvals: () => request<ApprovalsView>('/api/approvals'),
  notifications: () => request<NotificationsView>('/api/notifications'),
  notificationsRead: (up_to: number) => post<NotificationsView>('/api/notifications/read', { up_to }),
  stakeApprove: (id: number) => post(`/api/stake/orders/${id}/approve`),
  stakeReject: (id: number) => post(`/api/stake/orders/${id}/reject`),
  strategies: () => request<StrategyRow[]>('/api/strategies'),
  growth: (q: { starting_bet: number; odds: number; reinvest_pct: number; chance?: number; wallet?: number; steps?: number }) =>
    request<Growth>(`/api/strategies/growth?${new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)]))}`),
  exposure: () => request<Exposure>('/api/stake/exposure'),
  stakeBets: () => request<StakeBetRow[]>('/api/stake/bets'),
  cashout: (id: string) => post(`/api/stake/bets/${encodeURIComponent(id)}/cashout`),
  updateStrategy: (id: number, body: Partial<StrategyRow> & { resume?: boolean; confirm_real_money?: boolean }) =>
    patch<StrategyRow>(`/api/strategies/${id}`, body),
  runStrategies: () => post('/api/strategies/run'),
  autopilot: () => request<AutopilotView>('/api/strategies/autopilot'),
  previewStrategy: (id: number) => post<SlipPreview>(`/api/strategies/${id}/preview`),
  valueBets: (f: { model: string; market: string; league: string; source: string; min_edge: string }) =>
    request<ValueBets>(`/api/value?${new URLSearchParams(Object.entries(f).filter(([, v]) => v !== ''))}`),
  matchAnalysis: (id: number) => request<MatchAnalysis>(`/api/matches/${id}/analysis`),
  live: () => request<LiveView>('/api/live'),
  liveExplain: (id: number) => request<LiveExplain>(`/api/live/${id}/explain`),
  slips: () => request<SlipsView>('/api/slips'),
  flows: (money: FlowMoney) => request<FlowsView>(`/api/flows?money=${money}`),
  patterns: () => request<PatternsView>('/api/patterns'),
  startPatternRun: () => post<{ id: number }>('/api/patterns/runs'),
  matchPlayers: (id: number) => request<{ home: TeamPlayers; away: TeamPlayers }>(`/api/matches/${id}/players`),
  matchNews: (id: number) => request<MatchNews>(`/api/matches/${id}/news`),
  ledger: (status = '') => request<LedgerBet[]>(`/api/strategies/bets?limit=200${status ? `&status=${status}` : ''}`),
  /** every settled bet ever, real and pretend money apart (the ledger lists only the newest bets) */
  betTotals: () => request<Partial<Record<'real' | 'paper', { bets: number; staked: number; profit: number }>>>('/api/strategies/bets/totals'),
  automation: () => request<Automation>('/api/strategies/automation'),
  resultsSummary: (source: string) => request<ResultsSummary>(`/api/bet-results/summary?source=${source}`),
  resultLegs: (q: { status?: string; money?: string }) =>
    request<BetLegRow[]>(`/api/bet-results/legs?${new URLSearchParams(Object.entries(q).filter(([, v]) => v))}`),
  pickCalibration: () => request<PickCalibration>('/api/bet-results/calibration'),
  learning: () => request<Learning>('/api/bet-results/learning'),
  refreshResults: () => post<{ legs: Record<string, number>; picks: Record<string, unknown> }>('/api/bet-results/refresh'),
  resultsStatus: () => request<ResultsStatus>('/api/results/status'),
  identityReview: () => request<IdentityReview>('/api/identity/review'),
  resolveMapping: (id: number, teamId: number) => post(`/api/identity/${id}/resolve`, { team_id: teamId }),
  rejectMapping: (id: number) => post(`/api/identity/${id}/reject`),
  unmapMapping: (id: number) => post(`/api/identity/${id}/unmap`),
  undoTeamMerge: (id: number) => post(`/api/identity/merges/${id}/undo`),
  logs: (f: LogFilter, beforeId?: number) =>
    request<{ events: LogEvent[]; limit: number }>(`/api/logs?${new URLSearchParams(
      Object.entries({ ...f, before_id: beforeId ?? '' })
        .filter(([, v]) => v !== '' && v !== false)
        .map(([k, v]) => [k, String(v)]),
    )}`),
  logSummary: () => request<LogSummary>('/api/logs/summary'),
  logComponents: () => request<string[]>('/api/logs/components'),
  openLogWindow: () => post<{ ok: boolean; title: string }>('/api/logs/open-window'),
  /** A page that crashed while drawing: kept in the app's log (Logs page, component "dashboard"). */
  reportDashboardError: (body: { message: string; page: string; stack?: string }) =>
    post<{ ok: boolean }>('/api/logs/dashboard', body),
  /** Stop everything: the app, the database and Docker Desktop (after the owner confirmed). */
  stopEverything: () => post<{ stopping: boolean; unfinished_orders: number }>('/api/system/stop', { confirm: true }),
}
