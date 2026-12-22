from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base class for all SportsAnalyzer database models."""


class RawProviderObservation(Base):
    """
    Immutable observation of a response received from an external provider.

    Provider-specific payloads remain untouched. This table is intentionally
    independent of the canonical sports domain model so that new providers
    can be added without changing the raw ingestion contract.
    """

    __tablename__ = "raw_provider_observations"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )

    provider_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    endpoint: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
    )

    request_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        nullable=False,
    )

    entity_type: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    provider_entity_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    provider_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    request_parameters: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    response_headers: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    payload_format: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    payload_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    payload: Mapped[dict[str, Any] | list[Any] | str | int | float | bool | None] = (
        mapped_column(
            JSONB,
            nullable=False,
        )
    )

    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    http_status: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    # The last time the same answer came back (code review D8): identical answers aren't stored again, so
    # received_at stays the first time it was seen and this says it is still current.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_raw_provider_observations_request",
            "provider_name",
            "endpoint",
            "request_parameters",
            "received_at",
        ),
        Index(
            "ix_raw_provider_observations_provider_endpoint",
            "provider_name",
            "endpoint",
        ),
        Index(
            "ix_raw_provider_observations_provider_entity",
            "provider_name",
            "entity_type",
            "provider_entity_id",
        ),
        Index(
            "ix_raw_provider_observations_payload_hash",
            "provider_name",
            "payload_hash",
        ),
        Index(
            "ix_raw_provider_observations_received_at",
            "received_at",
        ),
    )

# ---------------------------------------------------------------------------
# Canonical football model
#
# One row per real-world thing, whichever providers mention it. Provider IDs
# live only in ProviderEntityMapping.
# ---------------------------------------------------------------------------


class Competition(Base):
    __tablename__ = "competitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    country: Mapped[str] = mapped_column(String(64), nullable=False)
    tier: Mapped[int] = mapped_column(SmallInteger, nullable=False)


class Season(Base):
    __tablename__ = "seasons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competitions.id", ondelete="CASCADE"), nullable=False
    )
    start_year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    label: Mapped[str] = mapped_column(String(16), nullable=False)

    __table_args__ = (UniqueConstraint("competition_id", "start_year"),)


class TeamMerge(Base):
    """An automatic team merge (backend/identity/team_merge.py): the deleted team's row and the ids of every row
    moved to the kept team, so it can be undone from Identity review (code review D6)."""

    __tablename__ = "team_merges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    drop_id: Mapped[int] = mapped_column(Integer, nullable=False)
    keep_id: Mapped[int] = mapped_column(Integer, nullable=False)
    drop_name: Mapped[str | None] = mapped_column(String(200))
    keep_name: Mapped[str | None] = mapped_column(String(200))
    provider: Mapped[str | None] = mapped_column(String(64))
    votes: Mapped[int | None] = mapped_column(Integer)
    drop_team: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    moved: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    merged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_team_merges_pair", "drop_id", "keep_id"),)


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    country: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_teams_country_name", "country", "name"),)


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_id: Mapped[int] = mapped_column(ForeignKey("competitions.id"), nullable=False)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"), nullable=False)
    match_date: Mapped[date] = mapped_column(Date, nullable=False)
    kickoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    home_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), nullable=False)
    away_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # scheduled | finished
    home_goals: Mapped[int | None] = mapped_column(SmallInteger)
    away_goals: Mapped[int | None] = mapped_column(SmallInteger)
    ht_home_goals: Mapped[int | None] = mapped_column(SmallInteger)
    ht_away_goals: Mapped[int | None] = mapped_column(SmallInteger)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("home_team_id", "away_team_id", "match_date", name="uq_matches_teams_date"),
        Index("ix_matches_season_date", "season_id", "match_date"),
        Index("ix_matches_date", "match_date"),
    )


class OddsQuote(Base):
    """One price for one selection. Historical and closing odds share this table."""

    __tablename__ = "odds_quotes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    match_id: Mapped[int] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)  # who reported it
    bookmaker: Mapped[str] = mapped_column(String(32), nullable=False)  # pinnacle, bet365, avg, max
    market: Mapped[str] = mapped_column(String(16), nullable=False)  # 1x2, ou25
    selection: Mapped[str] = mapped_column(String(16), nullable=False)  # home, draw, away, over, under
    price: Mapped[Decimal] = mapped_column(Numeric(8, 3), nullable=False)
    is_closing: Mapped[bool] = mapped_column(Boolean, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "match_id", "source", "bookmaker", "market", "selection", "is_closing",
            name="uq_odds_quotes_identity",
        ),
    )


class ProviderEntityMapping(Base):
    """How one provider's ID for a team (or match, player...) maps to our canonical row.

    status: active (resolved), unresolved (needs review), rejected (not one of ours).
    """

    __tablename__ = "provider_entity_mappings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_label: Mapped[str] = mapped_column(String(200), nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    canonical_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    method: Mapped[str | None] = mapped_column(String(48))
    confidence: Mapped[float | None] = mapped_column(Float)
    candidates: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("provider_name", "entity_type", "provider_entity_id",
                         name="uq_provider_entity_mappings_key"),
        Index("ix_provider_entity_mappings_status", "entity_type", "status"),
        Index("ix_provider_entity_mappings_canonical", "entity_type", "canonical_id"),
    )


# ---------------------------------------------------------------------------
# Models and predictions
# ---------------------------------------------------------------------------


class ModelRun(Base):
    """One training/backtest run of one model. Metrics are computed on real results."""

    __tablename__ = "model_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model: Mapped[str] = mapped_column(String(48), nullable=False)  # elo, dixon_coles, blend
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # backtest | live
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    trained_until: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_model_runs_model_kind", "model", "kind", "created_at"),
        # One live run per model (code review L11): the training process and the loop's refresh used to race.
        Index("uq_model_runs_live", "model", unique=True, postgresql_where=text("kind = 'live'")),
    )


class Prediction(Base):
    """A model's pre-match probabilities for one match. Never derived from odds."""

    __tablename__ = "predictions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("model_runs.id", ondelete="CASCADE"), nullable=False)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    p_home: Mapped[float] = mapped_column(Float, nullable=False)
    p_draw: Mapped[float] = mapped_column(Float, nullable=False)
    p_away: Mapped[float] = mapped_column(Float, nullable=False)
    p_over25: Mapped[float | None] = mapped_column(Float)
    p_btts: Mapped[float | None] = mapped_column(Float)
    exp_home_goals: Mapped[float | None] = mapped_column(Float)
    exp_away_goals: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        UniqueConstraint("run_id", "match_id", name="uq_predictions_run_match"),
        Index("ix_predictions_match", "match_id"),
    )


class ForwardPrediction(Base):
    """A model's prediction for a future match, frozen at kickoff and scored after the result.

    This is the honest test: predictions are recorded BEFORE the match and can't be changed after.
    """

    __tablename__ = "forward_predictions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    model: Mapped[str] = mapped_column(String(48), nullable=False)
    kickoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    p_home: Mapped[float] = mapped_column(Float, nullable=False)
    p_draw: Mapped[float] = mapped_column(Float, nullable=False)
    p_away: Mapped[float] = mapped_column(Float, nullable=False)
    p_over25: Mapped[float | None] = mapped_column(Float)
    p_btts: Mapped[float | None] = mapped_column(Float)
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")  # before calibration
    # filled in after the match
    outcome: Mapped[str | None] = mapped_column(String(8))  # home draw away
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    logloss_1x2: Mapped[float | None] = mapped_column(Float)
    correct_1x2: Mapped[bool | None] = mapped_column(Boolean)

    __table_args__ = (
        UniqueConstraint("match_id", "model", name="uq_forward_predictions_match_model"),
        Index("ix_forward_predictions_model_settled", "model", "settled_at"),
    )


class MockBet(Base):
    """A pretend bet placed from a forward prediction (no money). Settled on the real result."""

    __tablename__ = "mock_bets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    prediction_id: Mapped[int] = mapped_column(ForeignKey("forward_predictions.id", ondelete="CASCADE"), nullable=False)
    rule: Mapped[str] = mapped_column(String(24), nullable=False)  # favourite | value
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    selection: Mapped[str] = mapped_column(String(8), nullable=False)
    p_model: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float | None] = mapped_column(Float)  # pre-match price, used only as the payout
    stake: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)  # open won lost
    profit: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (UniqueConstraint("prediction_id", "rule", "market", "selection", name="uq_mock_bets_pick"),)


class NewsArticle(Base):
    """A football news article (headline + summary), collected by the news spider."""

    __tablename__ = "news_articles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    external_id: Mapped[str] = mapped_column(String(80), nullable=False)
    league: Mapped[str | None] = mapped_column(String(8))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    headline: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    topics: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    sentiment: Mapped[float] = mapped_column(Float, nullable=False)  # -1 bad news .. +1 good news
    injury: Mapped[bool] = mapped_column(Boolean, nullable=False)
    signals: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")

    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_news_articles_provider_id"),
        Index("ix_news_articles_published", "published_at"),
    )


class NewsMention(Base):
    """A team (and optionally a player) an article is about."""

    __tablename__ = "news_mentions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    provider_team_id: Mapped[str | None] = mapped_column(String(40))
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    weight: Mapped[float] = mapped_column(Float, nullable=False)  # 1 when the article is about one team
    # Player rows only: what the article says about his availability (out / doubt / back), or None.
    status: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (Index("ix_news_mentions_team", "team_id", "article_id"),
                      Index("ix_news_mentions_player", "player_id", "article_id"))


class CollectorTask(Base):
    """One request the background collector will make (or made) to a free API provider."""

    __tablename__ = "collector_tasks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)  # e.g. injuries, fixtures, fixture_players
    endpoint: Mapped[str] = mapped_column(String(300), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)  # lower runs first
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # pending done failed unavailable
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    items: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Not before this time: the back-off after a network error, 429 or 5xx, and when a failed task is queued again
    # (code review D1).
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("provider", "endpoint", "params", name="uq_collector_tasks_request"),
        Index("ix_collector_tasks_queue", "provider", "status", "priority", "id"),
    )


class ProviderUsage(Base):
    """Requests made to each provider per (UTC) day, so free-plan quotas are never exceeded."""

    __tablename__ = "provider_usage"

    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    errors: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    remaining_reported: Mapped[int | None] = mapped_column(Integer)  # what the provider says is left today


class TrainingRun(Base):
    """One training job for the ML models (XGBoost / neural net), started from the dashboard or CLI.

    `progress` holds the live state (model, season fold, step, the current loss curve);
    `results` holds per-model fold summaries and final metrics once each model is done.
    """

    __tablename__ = "training_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    models: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # queued running finished failed stopped
    device: Mapped[str | None] = mapped_column(String(80))
    pid: Mapped[int | None] = mapped_column(Integer)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    results: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PatternRun(Base):
    """One run of the pattern finder (backend/patterns.py): what it tested, found and confirmed, the
    walk-forward test of the corrector (raw vs corrected log loss per market and season), the decision
    per market (adopted or not, with the numbers) and the corrector it fitted for live predictions."""

    __tablename__ = "pattern_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # queued running finished failed
    trigger: Mapped[str] = mapped_column(String(24), nullable=False)  # training automation manual
    training_run_id: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String(48), nullable=False)
    pid: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    evaluation: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    decision: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    correctors: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    proposals: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Pattern(Base):
    """A segment where the betting model was found to be systematically wrong, remembered across runs:
    when it was first found and confirmed, how often since, its latest numbers, and whether the live
    corrector acts on it."""

    __tablename__ = "patterns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(400), unique=True, nullable=False)
    market: Mapped[str] = mapped_column(String(8), nullable=False)
    selection: Mapped[str] = mapped_column(String(8), nullable=False)
    labels: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    conditions: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    columns: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # candidate confirmed faded
    times_found: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    times_confirmed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    first_found_run_id: Mapped[int | None] = mapped_column(Integer)
    first_found_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_id: Mapped[int | None] = mapped_column(Integer)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    in_corrector: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    acted_on: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    weight: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (Index("ix_patterns_status", "status"),)


class PatternFinding(Base):
    """What one run measured for one pattern (its history over time)."""

    __tablename__ = "pattern_findings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("pattern_runs.id", ondelete="CASCADE"), nullable=False)
    pattern_id: Mapped[int] = mapped_column(ForeignKey("patterns.id", ondelete="CASCADE"), nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    discovery: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    confirmation: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    shift: Mapped[float | None] = mapped_column(Float)
    weight: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (UniqueConstraint("run_id", "pattern_id", name="uq_pattern_findings_run_pattern"),
                      Index("ix_pattern_findings_pattern", "pattern_id"))


# ---------------------------------------------------------------------------
# Scraper (Scrapy) runs and what they collected
# ---------------------------------------------------------------------------


class ScrapeRun(Base):
    """One Scrapy crawl started from the dashboard or CLI."""

    __tablename__ = "scrape_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    spider: Mapped[str] = mapped_column(String(64), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # queued running finished failed stopped
    pid: Mapped[int | None] = mapped_column(Integer)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScrapedItem(Base):
    """Everything a spider yields, as scraped (odds and betting data are stripped before storing)."""

    __tablename__ = "scraped_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("scrape_runs.id", ondelete="SET NULL"))
    spider: Mapped[str] = mapped_column(String(64), nullable=False)
    item_type: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(128), nullable=False)  # e.g. ESPN event id
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    loaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scraped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("spider", "item_type", "key", name="uq_scraped_items_key"),
        Index("ix_scraped_items_run", "run_id", "id"),
    )


# ---------------------------------------------------------------------------
# Players and who was on the pitch
# ---------------------------------------------------------------------------


class Player(Base):
    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    position: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PlayerTeam(Base):
    """Each player's current club, one row per player (rebuilt with the Players page table).

    From his latest lineup, cross-checked with football-data.org squad lists
    (backend/models/player_stats.py). The Players page, news linking and match analysis read it.
    """

    __tablename__ = "player_teams"

    player_id: Mapped[int] = mapped_column(ForeignKey("players.id", ondelete="CASCADE"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), nullable=False)
    league: Mapped[str | None] = mapped_column(String(8))  # the club's current division (None if it has none)
    tier: Mapped[int | None] = mapped_column(SmallInteger)
    current: Mapped[bool] = mapped_column(Boolean, nullable=False)  # still at the club now
    source: Mapped[str | None] = mapped_column(String(32))  # lineups / squad list / lineups + squad list
    season: Mapped[str | None] = mapped_column(String(16))  # latest season he played for the club
    apps: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_played: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (Index("ix_player_teams_team", "team_id", "current"),)


class MatchPlayer(Base):
    """One player's participation in one match: on-pitch minutes and basic stats."""

    __tablename__ = "match_players"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), nullable=False)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), nullable=False)
    started: Mapped[bool] = mapped_column(Boolean, nullable=False)
    minute_on: Mapped[int | None] = mapped_column(SmallInteger)  # None = unused substitute
    minute_off: Mapped[int | None] = mapped_column(SmallInteger)
    position: Mapped[str | None] = mapped_column(String(16))
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")

    __table_args__ = (
        UniqueConstraint("match_id", "player_id", name="uq_match_players_match_player"),
        Index("ix_match_players_player", "player_id"),
        Index("ix_match_players_team", "team_id", "match_id"),
    )


class MatchEvent(Base):
    """Goals, substitutions and cards with their minute."""

    __tablename__ = "match_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    minute: Mapped[int | None] = mapped_column(SmallInteger)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # goal, own_goal, penalty_goal, sub, yellow, red
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    other_player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))  # assist / player off

    __table_args__ = (Index("ix_match_events_match", "match_id"),)


class TeamMatchStats(Base):
    """Team-level match stats (possession, passes, shots, crosses...) used for style maps."""

    __tablename__ = "team_match_stats"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), nullable=False)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (UniqueConstraint("match_id", "team_id", name="uq_team_match_stats"),)


class AfPlayerMatch(Base):
    """One player's stats in one finished match, from API-Football match details (fixtures?ids=).

    Kept under API-Football's own ids (fixture, team, player); backend/models/af_inputs.py maps fixtures
    and teams to ours through provider_entity_mappings when the features are built. Never odds."""

    __tablename__ = "af_player_matches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_fixture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_team_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_player_id: Mapped[int] = mapped_column(Integer, nullable=False)
    player_name: Mapped[str] = mapped_column(String(120), nullable=False)
    match_date: Mapped[date] = mapped_column(Date, nullable=False)
    position: Mapped[str | None] = mapped_column(String(8))
    started: Mapped[bool] = mapped_column(Boolean, nullable=False)
    minutes: Mapped[int | None] = mapped_column(SmallInteger)
    rating: Mapped[float | None] = mapped_column(Float)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")

    __table_args__ = (
        UniqueConstraint("af_fixture_id", "af_player_id", name="uq_af_player_matches"),
        Index("ix_af_player_matches_team_date", "af_team_id", "match_date"),
    )


# API-Football's league-season and club data (Pro plan, backend/collector/af_season_data.py), under API-Football's own
# ids. Standings, team season stats and player season stats are END-OF-SEASON (or today's) totals: a model may use
# them only for later seasons, never for matches of the same season. Never odds.


class AfVenue(Base):
    __tablename__ = "af_venues"

    af_venue_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(String(160))
    address: Mapped[str | None] = mapped_column(String(240))
    city: Mapped[str | None] = mapped_column(String(120))
    capacity: Mapped[int | None] = mapped_column(Integer)
    surface: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AfTeam(Base):
    __tablename__ = "af_teams"

    af_team_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    code: Mapped[str | None] = mapped_column(String(8))
    country: Mapped[str | None] = mapped_column(String(80))
    founded: Mapped[int | None] = mapped_column(SmallInteger)
    national: Mapped[bool | None] = mapped_column(Boolean)
    af_venue_id: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AfTeamSeason(Base):
    """API-Football's season statistics of one club in one league-season (teams/statistics), numbers flattened:
    e.g. goals_for_total_home, clean_sheet_total, cards_yellow_76-90_total, formation_4-3-3."""

    __tablename__ = "af_team_seasons"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_league_id: Mapped[int] = mapped_column(Integer, nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    af_team_id: Mapped[int] = mapped_column(Integer, nullable=False)
    form: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("af_league_id", "season", "af_team_id", name="uq_af_team_seasons"),)


class AfStanding(Base):
    __tablename__ = "af_standings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_league_id: Mapped[int] = mapped_column(Integer, nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    group_name: Mapped[str] = mapped_column(String(160), nullable=False, server_default="")
    af_team_id: Mapped[int] = mapped_column(Integer, nullable=False)
    rank: Mapped[int | None] = mapped_column(SmallInteger)
    points: Mapped[int | None] = mapped_column(SmallInteger)
    played: Mapped[int | None] = mapped_column(SmallInteger)
    won: Mapped[int | None] = mapped_column(SmallInteger)
    drawn: Mapped[int | None] = mapped_column(SmallInteger)
    lost: Mapped[int | None] = mapped_column(SmallInteger)
    goals_for: Mapped[int | None] = mapped_column(SmallInteger)
    goals_against: Mapped[int | None] = mapped_column(SmallInteger)
    goal_diff: Mapped[int | None] = mapped_column(SmallInteger)
    form: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(String(240))
    home: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    away: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    provider_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("af_league_id", "season", "group_name", "af_team_id", name="uq_af_standings"),)


class AfPlayerSeason(Base):
    """One player's season in one league for one club (players?league&season), numbers flattened (shots_total,
    passes_key, duels_won...). A player who moved mid-season has one row per club."""

    __tablename__ = "af_player_seasons"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_player_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_team_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_league_id: Mapped[int] = mapped_column(Integer, nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    player_name: Mapped[str] = mapped_column(String(120), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(Date)
    nationality: Mapped[str | None] = mapped_column(String(80))
    height_cm: Mapped[int | None] = mapped_column(SmallInteger)
    weight_kg: Mapped[int | None] = mapped_column(SmallInteger)
    position: Mapped[str | None] = mapped_column(String(20))
    appearances: Mapped[int | None] = mapped_column(SmallInteger)
    lineups: Mapped[int | None] = mapped_column(SmallInteger)
    minutes: Mapped[int | None] = mapped_column(Integer)
    rating: Mapped[float | None] = mapped_column(Float)
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("af_player_id", "af_team_id", "af_league_id", "season", name="uq_af_player_seasons"),
        Index("ix_af_player_seasons_league_season", "af_league_id", "season"),
    )


class AfSeasonLeader(Base):
    """Top scorers, assists, yellow and red cards of a league-season (players/top*): one row per listed player."""

    __tablename__ = "af_season_leaders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_league_id: Mapped[int] = mapped_column(Integer, nullable=False)
    season: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    list_name: Mapped[str] = mapped_column(String(40), nullable=False)
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    af_player_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_team_id: Mapped[int | None] = mapped_column(Integer)
    player_name: Mapped[str] = mapped_column(String(120), nullable=False)
    value: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (UniqueConstraint("af_league_id", "season", "list_name", "rank", name="uq_af_season_leaders"),)


class AfCoach(Base):
    __tablename__ = "af_coaches"

    af_coach_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(Date)
    nationality: Mapped[str | None] = mapped_column(String(80))
    af_team_id: Mapped[int | None] = mapped_column(Integer)  # the club API-Football lists them at now
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AfCoachSpell(Base):
    """One coach at one club from a start date (coachs?team=: the coach's whole career, not only that club)."""

    __tablename__ = "af_coach_spells"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    af_coach_id: Mapped[int] = mapped_column(Integer, nullable=False)
    af_team_id: Mapped[int] = mapped_column(Integer, nullable=False)
    team_name: Mapped[str | None] = mapped_column(String(160))
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        UniqueConstraint("af_coach_id", "af_team_id", "start_date", name="uq_af_coach_spells"),
        Index("ix_af_coach_spells_team", "af_team_id", "start_date"),
    )


class AfTrophy(Base):
    """A coach's or player's trophy or final placing (trophies?coachs= / players=)."""

    __tablename__ = "af_trophies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    entity: Mapped[str] = mapped_column(String(8), nullable=False)  # coach | player
    af_entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    league: Mapped[str] = mapped_column(String(160), nullable=False)
    country: Mapped[str] = mapped_column(String(80), nullable=False, server_default="")
    season: Mapped[str] = mapped_column(String(20), nullable=False, server_default="")
    place: Mapped[str] = mapped_column(String(40), nullable=False, server_default="")

    __table_args__ = (
        UniqueConstraint("entity", "af_entity_id", "league", "country", "season", "place", name="uq_af_trophies"),
    )


# ---------------------------------------------------------------------------
# Stake execution (browser helper)
# ---------------------------------------------------------------------------


class AppSetting(Base):
    """Small key/value store for switches the user flips on the dashboard."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class StakeOperation(Base):
    """A GraphQL request shape learned from the user's own Stake tab (no headers, no token)."""

    __tablename__ = "stake_operations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # query | mutation
    query: Mapped[str] = mapped_column(Text, nullable=False)
    sample_variables: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    seen_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StakeOutcome(Base):
    """A selectable outcome seen on a Stake page, with its price at that moment.

    Prices here are bet payouts only. Prediction models never read this table (README §5.0).
    """

    __tablename__ = "stake_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    outcome_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    stake_fixture_id: Mapped[str | None] = mapped_column(String(64), index=True)
    market_code: Mapped[str | None] = mapped_column(String(16))  # Betradar market id: 1=1x2, 18=total, 29=BTTS
    specifiers: Mapped[str | None] = mapped_column(String(64))  # e.g. "total=2.5"
    selection: Mapped[str | None] = mapped_column(String(16))  # home draw away over under yes no
    fixture_name: Mapped[str | None] = mapped_column(String(200))
    market_name: Mapped[str | None] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    price: Mapped[float | None] = mapped_column(Float)
    active: Mapped[bool | None] = mapped_column(Boolean)
    seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StakeOrder(Base):
    """A bet the system wants to place. Moves: pending_approval -> approved -> sent -> placed|failed.

    Can also be rejected (by the user) or blocked (by a guardrail).
    """

    __tablename__ = "stake_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    source: Mapped[str] = mapped_column(String(120), nullable=False)  # manual_test | strategy:<name> | cashout
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="bet")  # bet | multi | cashout
    outcome_ids: Mapped[list[str] | None] = mapped_column(JSONB)  # multi legs
    target_bet_id: Mapped[str | None] = mapped_column(String(128))  # cash-out: which Stake bet
    price_at_creation: Mapped[float | None] = mapped_column(Float)
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id"))
    outcome_id: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    min_price: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    status_detail: Mapped[str | None] = mapped_column(Text)
    request_preview: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    stake_bet_id: Mapped[str | None] = mapped_column(String(128))
    placed_price: Mapped[float | None] = mapped_column(Float)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_stake_orders_status", "status", "created_at"),)


class StakeFixture(Base):
    """A football match as Stake lists it, linked to our canonical match when possible."""

    __tablename__ = "stake_fixtures"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # Stake fixture id
    slug: Mapped[str | None] = mapped_column(String(200))
    ext_id: Mapped[str | None] = mapped_column(String(64))  # e.g. sr:match:72221418
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    home_name: Mapped[str | None] = mapped_column(String(120))
    away_name: Mapped[str | None] = mapped_column(String(120))
    tournament: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str | None] = mapped_column(String(64))
    sport: Mapped[str | None] = mapped_column(String(32))
    league_code: Mapped[str | None] = mapped_column(String(16))  # our league, if tracked
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="SET NULL"))
    link_detail: Mapped[str | None] = mapped_column(String(200))
    seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ---------------------------------------------------------------------------
# Strategies (paper / approve / auto) and their bets
# ---------------------------------------------------------------------------


class Strategy(Base):
    """A betting strategy with its own bankroll.

    kind:   flat (stake_pct of the pot) | kelly (kelly_fraction x Kelly stake)
            | compound (ladder: starting_bet, then last stake + reinvest_pct of each win; back to the start on a loss)
            | fixed (starting_bet on every bet or slip; several can be open at once)
            | chain (simple setup: new slips at starting_bet; a won slip's stake + reinvest_pct of its profit goes on
              the next slip of its chain, a loss ends the chain; several chains run at once)
    mode:   paper (simulated) | approve (real, waits for your click) | auto (real, no click)
    reinvest_pct: share of each win's profit that goes back into the pot (the rest is banked).
    """

    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="paper")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    paused_reason: Mapped[str | None] = mapped_column(String(200))
    peak_reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # Resume: the peak counts from here
    model: Mapped[str] = mapped_column(String(32), nullable=False, server_default="blend")
    bankroll_start: Mapped[float] = mapped_column(Float, nullable=False)
    reinvest_pct: Mapped[float] = mapped_column(Float, nullable=False, server_default="100")
    stake_pct: Mapped[float] = mapped_column(Float, nullable=False, server_default="2")
    kelly_fraction: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.25")
    max_stake: Mapped[float] = mapped_column(Float, nullable=False, server_default="1")
    min_edge: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.05")
    min_price: Mapped[float] = mapped_column(Float, nullable=False, server_default="1.3")
    max_price: Mapped[float] = mapped_column(Float, nullable=False, server_default="6")
    min_prob: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")  # confidence band
    max_prob: Mapped[float] = mapped_column(Float, nullable=False, server_default="1")
    # bet_style: singles (one bet per pick) | multi (one slip of several legs)
    bet_style: Mapped[str] = mapped_column(String(16), nullable=False, server_default="singles")
    multi_legs: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")  # multi without a target
    target_odds: Mapped[float | None] = mapped_column(Float)  # multi: build the best slip near these total odds
    # multi: each leg must have at least this much value (None = strategies.multi.min_leg_edge)
    leg_min_edge: Mapped[float | None] = mapped_column(Float)
    markets: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default='["1x2"]')
    leagues: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")  # [] = all
    # A flow: one slip at the stake per slip, each win rolling onto the next slip, at most max_slips_per_flow slips,
    # then its winnings are banked; max_flows_per_day new flows a day (owner, 2026-12-11; [strategies.flows]).
    max_slips_per_flow: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    max_flows_per_day: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    drawdown_stop_pct: Mapped[float] = mapped_column(Float, nullable=False, server_default="20")
    starting_bet: Mapped[float | None] = mapped_column(Float)  # compound ladder / fixed: the stake (ladder: first one)
    # pick_by: value (the biggest edge, the original rules) | chance (the simple setup: the slip with the best chance
    # of winning that reaches the wanted total odds, or the N likeliest picks; each leg needs
    # strategies.simple.min_leg_value value since 2026-12-19)
    pick_by: Mapped[str] = mapped_column(String(16), nullable=False, server_default="value")
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")  # hidden, bets kept
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StrategyBet(Base):
    """One bet a strategy decided to make (simulated in paper mode, real otherwise)."""

    __tablename__ = "strategy_bets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id", ondelete="CASCADE"), nullable=False)
    # compounding chain (stake kind "chain"): the won bet whose return funded this one
    chain_from: Mapped[int | None] = mapped_column(ForeignKey("strategy_bets.id", ondelete="SET NULL"))
    # which slip of its flow this is: 1 = a new flow, 2 = funded by one win, ... (singles: always 1)
    flow_step: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # a slip that rolls on a win: {"from": slip id, "returned": its return, "reinvest_pct": in force when this slip was
    # made, "due": the stake that was due before any cap} (Flows page checks each roll against it; null before 2026-12-22)
    roll: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id"), nullable=False)
    market: Mapped[str] = mapped_column(String(16), nullable=False)  # 1x2 | ou25 | btts
    selection: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    p_model: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    price_source: Mapped[str] = mapped_column(String(32), nullable=False)  # stake | market_avg
    edge: Mapped[float] = mapped_column(Float, nullable=False)
    stake: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open")  # open won lost void
    profit: Mapped[float | None] = mapped_column(Float)
    stake_order_id: Mapped[int | None] = mapped_column(ForeignKey("stake_orders.id", ondelete="SET NULL"))
    legs: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)  # multi bets: one entry per selection
    # Real bets: what Stake itself says (won / lost / void / cashout) and paid; mismatch = it disagrees
    # with our own result from the final scores (Stake's wins: it is what pays).
    stake_result: Mapped[str | None] = mapped_column(String(16))
    stake_payout: Mapped[float | None] = mapped_column(Float)
    mismatch: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("strategy_id", "match_id", "market", name="uq_strategy_bets_one_per_market"),
        Index("ix_strategy_bets_status", "status", "match_id"),
    )


class BetLeg(Base):
    """One selection of one bet, with its own result: every leg of every multi, every single,
    paper and real (strategy bets, and real Stake orders placed by the helper without a strategy).

    status = the selection's result on the pitch (open / won / lost / void), also for a slip that
    was voided because it never reached Stake (its pick still won or lost). our_result comes from
    our final scores, stake_result from Stake's own leg status; Stake's wins when both exist and a
    disagreement sets `mismatch`. p_model is the model's own chance, p_used the chance the betting
    decision used (after the selected-pick correction, backend/evaluation/picks.py).
    """

    __tablename__ = "bet_legs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    strategy_bet_id: Mapped[int | None] = mapped_column(ForeignKey("strategy_bets.id", ondelete="CASCADE"))
    stake_order_id: Mapped[int | None] = mapped_column(ForeignKey("stake_orders.id", ondelete="SET NULL"))
    stake_bet_id: Mapped[str | None] = mapped_column(String(128))  # Stake's own bet id (real bets)
    leg_index: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    legs_total: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # paper approve auto manual
    strategy_id: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str | None] = mapped_column(String(48))
    match_id: Mapped[int | None] = mapped_column(ForeignKey("matches.id", ondelete="SET NULL"))
    league: Mapped[str | None] = mapped_column(String(16))
    market: Mapped[str | None] = mapped_column(String(16))  # 1x2 ou25 btts (None: a Stake market we don't model)
    selection: Mapped[str | None] = mapped_column(String(16))
    outcome_id: Mapped[str | None] = mapped_column(String(128))  # Stake outcome
    label: Mapped[str] = mapped_column(String(300), nullable=False)
    p_model: Mapped[float | None] = mapped_column(Float)
    p_used: Mapped[float | None] = mapped_column(Float)
    # The model's chance before the forward-test temperature (code review L9): what the pick correction is fitted on.
    p_untempered: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    price_source: Mapped[str | None] = mapped_column(String(32))
    slip_status: Mapped[str | None] = mapped_column(String(16))  # the whole bet: open won lost void
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default="open")  # open won lost void
    our_result: Mapped[str | None] = mapped_column(String(8))
    stake_result: Mapped[str | None] = mapped_column(String(8))
    stake_status: Mapped[str | None] = mapped_column(String(32))  # Stake's word for the leg, as sent
    mismatch: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    home_goals: Mapped[int | None] = mapped_column(SmallInteger)
    away_goals: Mapped[int | None] = mapped_column(SmallInteger)
    kickoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("strategy_bet_id", "leg_index", name="uq_bet_legs_strategy_bet"),
        UniqueConstraint("stake_order_id", "leg_index", name="uq_bet_legs_stake_order"),
        Index("ix_bet_legs_status", "status"),
        Index("ix_bet_legs_match", "match_id"),
    )


class StakeBet(Base):
    """A bet as it exists on Stake right now (read by the helper from your My Bets list).

    Gives the real stake, potential payout, status and current cash-out value.
    """

    __tablename__ = "stake_bets"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)  # Stake bet id
    status: Mapped[str | None] = mapped_column(String(32))
    active: Mapped[bool | None] = mapped_column(Boolean)
    amount: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    potential_multiplier: Mapped[float | None] = mapped_column(Float)
    payout: Mapped[float | None] = mapped_column(Float)
    cashout_multiplier: Mapped[float | None] = mapped_column(Float)
    cashout_disabled: Mapped[bool | None] = mapped_column(Boolean)
    description: Mapped[str | None] = mapped_column(Text)
    placed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class LogEvent(Base):
    """One event from any part of the app (backend/core/eventlog.py): the single place to see what went wrong.

    Written by a background thread in every process (API, training, patterns, scraper) and by start.ps1/stop.ps1
    through the spool file. Read by the Logs page (/api/logs) and the salog terminal tool (tools/salog).
    """

    __tablename__ = "log_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    level: Mapped[str] = mapped_column(String(10), nullable=False)  # debug | info | warning | error | critical
    level_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # Python's number: 10 .. 50
    component: Mapped[str] = mapped_column(String(40), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    logger: Mapped[str | None] = mapped_column(String(120))
    process: Mapped[str | None] = mapped_column(String(60))  # api | training#12 | start.ps1 ...
    pid: Mapped[int | None] = mapped_column(Integer)
    run_id: Mapped[int | None] = mapped_column(Integer)  # training / pattern / scrape run
    order_id: Mapped[int | None] = mapped_column(Integer)  # stake_orders.id
    match_id: Mapped[int | None] = mapped_column(Integer)
    bet_id: Mapped[int | None] = mapped_column(Integer)  # strategy_bets.id
    context: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    exception: Mapped[str | None] = mapped_column(Text)  # the traceback, for errors

    __table_args__ = (
        Index("ix_log_events_at", "at"),
        Index("ix_log_events_component_at", "component", "at"),
        Index("ix_log_events_level_at", "level_no", "at"),
    )
