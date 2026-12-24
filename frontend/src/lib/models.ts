// Display names and one-line descriptions of the prediction models (names, not tunables).

export const MODEL_LABEL: Record<string, string> = {
  elo: 'Elo', dixon_coles: 'Dixon-Coles', blend: 'Blend (Elo + Dixon-Coles)', reg: 'Regression',
  xgb: 'XGBoost · global', xgb_league: 'XGBoost · per league', xgb_auto: 'XGBoost · auto',
  nn: 'Neural net · global', nn_league: 'Neural net · per league', nn_auto: 'Neural net · auto',
  ml_ensemble: 'ML ensemble',
}

export const MODEL_ABOUT: Record<string, string> = {
  elo: 'One rating per team, updated after every match. Predicts home/draw/away from the rating gap.',
  dixon_coles: 'Attack and defence strength per team from the chances they create and allow, recent matches weighted more. Gives every scoreline, so also Over/Under 2.5 and BTTS.',
  blend: 'Average of the Elo and Dixon-Coles home/draw/away probabilities; goal markets from Dixon-Coles.',
  reg: 'Two simple regressions on every input, held back firmly and averaged. Football results are mostly luck, and a cautious model copes with that best.',
  xgb: 'Gradient-boosted trees on form, ratings, shots, rest and head-to-head features; one model for all leagues.',
  xgb_league: 'The global XGBoost model with extra trees fine-tuned on each league.',
  xgb_auto: 'Per league, whichever of global / per-league XGBoost did better in earlier seasons.',
  nn: 'Residual neural net with a head per market, trained on all leagues.',
  nn_league: 'The global neural net fine-tuned on each league.',
  nn_auto: 'Per league, whichever of global / per-league neural net did better in earlier seasons.',
  ml_ensemble: 'Average of the trained models that clearly make it better. Which ones is decided at every training run (see the Training page).',
}

export const modelLabel = (model: string) => MODEL_LABEL[model] ?? model
/** The model whose reasons are shown, with the version used for the match's league. */
export const explainedBy = (e: { model?: string; variant?: string }) => modelLabel(e.variant === 'league' ? `${e.model}_league` : e.model ?? '')
