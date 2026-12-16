"""Typed domain models for A-share historical valuation quantile & strategy backtest.

Pure leaf models (no I/O, no provider/pipeline imports). Used by:
- ``finrobot/engine/compute/operators/valuation_backtest.py`` (pure causal engine)
- ``finrobot/engine/compute/coordinators/valuation_backtest.py`` (DataLayer glue)
- ``finrobot/routes/valuation.py`` (REST endpoint)
- ``finrobot/engine/pipelines/equity_research.py`` (pipeline step)
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

BacktestMetric = Literal["pe_ttm", "pb_mrq"]
BacktestMetricRequest = Literal["auto", "pe_ttm", "pb_mrq"]
BacktestDataBasis = Literal["verified_point_in_time", "vendor_historical", "unavailable"]
BacktestAdjustmentBasis = Literal["total_return", "qfq", "raw", "mixed", "unknown"]
BacktestBucketId = Literal["Q1", "Q2", "Q3", "Q4"]


class ValuationHistoryRow(BaseModel):
    """Single dated historical valuation observation."""

    trade_date: date
    pe_ttm: float | None = None
    pb_mrq: float | None = None
    total_market_cap: float | None = None
    total_shares: float | None = None


class CorporateActionEvent(BaseModel):
    """Implemented A-share cash dividend / bonus / stock-transfer corporate action."""

    ex_dividend_date: date
    cash_dividend_per_share: float = 0.0
    split_ratio: float = 1.0


class BacktestPriceBar(BaseModel):
    """Single historical daily price bar on the trading-session axis."""

    trade_date: date
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float
    volume: float | None = None


class BucketHorizonStats(BaseModel):
    """Forward-return distribution for one valuation bucket and holding horizon."""

    horizon_days: int
    daily_observations: int = 0
    monthly_sampled_observations: int = 0
    non_overlapping_observations: int = 0
    positive_count_monthly: int = 0
    positive_count_non_overlapping: int = 0
    win_rate_monthly: float | None = None
    win_rate_non_overlapping: float | None = None
    median_return_monthly: float | None = None
    mean_return_monthly: float | None = None
    p10_return_monthly: float | None = None
    median_return_non_overlapping: float | None = None


class QuantileBucketStats(BaseModel):
    """Summary statistics for one historical valuation quantile bucket."""

    bucket: BacktestBucketId
    label: str
    range_label: str
    horizons: list[BucketHorizonStats] = Field(default_factory=list)


class StrategyMetrics(BaseModel):
    """Performance metrics computed over the full daily NAV series."""

    total_return: float
    annualized_return: float | None = None
    max_drawdown: float
    sharpe_ratio: float | None = None
    time_in_market_pct: float = 1.0
    completed_trades: int = 0
    trade_win_rate: float | None = None
    open_position_at_end: bool = False


class BacktestCurvePoint(BaseModel):
    """Downsampled chart point (never used as input to KPI computation)."""

    trade_date: str
    strategy_nav: float
    buy_hold_nav: float
    quantile: float | None = None
    multiple: float | None = None
    in_position: bool = False
    session_index: int | None = None


class ValuationBacktestResult(BaseModel):
    """Complete deterministic historical valuation backtest output."""

    available: bool = False
    ticker: str
    metric_requested: BacktestMetricRequest = "auto"
    metric_used: BacktestMetric | None = None
    metric_selection_reason: str = ""
    data_basis: BacktestDataBasis = "unavailable"
    data_basis_note: str = ""
    adjustment_basis: BacktestAdjustmentBasis = "unknown"
    price_source: str | None = None
    valuation_source: str | None = None
    board_name: str | None = None
    industry_kind: str = "unknown"
    requested_years: int = 5
    lookback_days: int = 756
    min_warmup_days: int = 250
    evaluation_start: str | None = None
    evaluation_end: str | None = None
    valuation_as_of: str | None = None
    return_series_end: str | None = None
    total_trading_days: int = 0
    evaluated_days: int = 0
    current_multiple: float | None = None
    current_quantile: float | None = None
    current_bucket: BacktestBucketId | None = None
    current_zone_summary: str = ""
    buckets: list[QuantileBucketStats] = Field(default_factory=list)
    strategy: StrategyMetrics | None = None
    buy_hold: StrategyMetrics | None = None
    excess_return_vs_bh: float | None = None
    drawdown_reduction_vs_bh: float | None = None
    cost_assumptions: dict[str, Any] = Field(default_factory=dict)
    curve: list[BacktestCurvePoint] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def to_prompt_summary(self) -> str:
        """Compact, non-monetary deterministic summary safe for downstream LLM prompts."""
        if not self.available or self.metric_used is None:
            reason = self.warnings[0] if self.warnings else self.data_basis_note or "数据不足"
            return f"历史估值回测不可用（{reason}）。"
        metric_label = "PE(TTM)" if self.metric_used == "pe_ttm" else "PB(MRQ)"
        lines = [
            f"历史估值回测（口径：{self.data_basis}；指标：{metric_label}；评估区间：{self.evaluation_start} 至 {self.evaluation_end}，共 {self.evaluated_days} 个交易日）：",
        ]
        if self.current_multiple is not None and self.current_quantile is not None and self.current_bucket:
            lines.append(
                f"- 当前估值：{metric_label} {self.current_multiple:.2f}x，处于滚动 {self.lookback_days} 日窗口第 {self.current_quantile * 100:.1f}% 分位（{self.current_bucket}）；"
            )
        if self.current_zone_summary:
            lines.append(f"- 当前分位历史参考：{self.current_zone_summary}")
        if self.strategy is not None and self.buy_hold is not None:
            lines.append(
                f"- 估值择时策略（Q1 买 / Q4 卖，T+1 含模拟税费）累计收益 {self.strategy.total_return * 100:+.1f}%（最大回撤 {self.strategy.max_drawdown * 100:.1f}%，已平仓 {self.strategy.completed_trades} 笔），同期买入持有累计收益 {self.buy_hold.total_return * 100:+.1f}%（最大回撤 {self.buy_hold.max_drawdown * 100:.1f}%）。"
            )
        if self.warnings:
            lines.append(f"- 口径提示：{'; '.join(self.warnings[:3])}")
        return "\n".join(lines)
