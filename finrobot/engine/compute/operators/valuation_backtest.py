"""Pure, strictly causal A-share historical valuation quantile & strategy backtest.

Zero I/O, stdlib-only (no NumPy required). Key statistical & causal guarantees:
1. Prefix invariance: metric auto-selection uses ONLY the initial pre-evaluation
   burn-in window (``bars[:min_warmup_days]``), never future bars.
2. Strict causal rolling quantiles: on session ``t``, the reference window is
   ``W_t = {m_s : max(0, t - lookback_days) <= s < t, m_s > 0}`` (strictly before
   session ``t``), using midrank empirical percentile ``(#< + 0.5 * #=) / |W_t|``.
3. Session-calendar preservation: the price-bar sequence is the primary axis.
   Missing valuation rows inhibit new signals without dropping tradable days or
   forward-filling stale percentiles.
4. Honest sample accounting: forward returns report daily, monthly-sampled (20d),
   and calendar-anchored non-overlapping (stride = horizon) counts separately,
   excluding right-censored tails.
5. Explicit execution & cost modeling: signals at close ``t`` execute at close
   ``t + 1`` with explicit A-share T+1 sell eligibility, single-direction
   approximate limit-lock checks, and disclosed scenario transaction costs.
"""

from __future__ import annotations

import math
import re
import statistics
from datetime import date
from typing import Sequence

from finrobot.engine.models.valuation_backtest import (
    BacktestAdjustmentBasis,
    BacktestBucketId,
    BacktestCurvePoint,
    BacktestDataBasis,
    BacktestMetric,
    BacktestMetricRequest,
    BacktestPriceBar,
    BucketHorizonStats,
    CorporateActionEvent,
    QuantileBucketStats,
    StrategyMetrics,
    ValuationBacktestResult,
    ValuationHistoryRow,
)
from finrobot.engine.primitives.industry import AShareIndustryKind, is_a_share_financial_kind

_DEFAULT_LOOKBACK_DAYS = 756  # ~3 trading years
_DEFAULT_MIN_WARMUP_DAYS = 250  # ~1 trading year
_HORIZONS: tuple[int, ...] = (60, 120, 250)  # ~3M, ~6M, ~1Y
_MONTHLY_STRIDE = 20
_MIN_P10_SAMPLES = 5
_MAX_CURVE_POINTS = 120
_TRADING_DAYS_PER_YEAR = 252.0

# Scenario fee assumptions (disclosed explicitly; not a verified historical tariff table)
_BUY_COST_RATE = 0.00075   # 0.025% commission + 0.05% slippage
_SELL_COST_RATE = 0.00125  # 0.05% stamp duty + 0.025% commission + 0.05% slippage
_SHARPE_RF_ANNUAL = 0.02   # 2.0% CNY 10Y proxy (cash yield in strategy stays 0%)

_BUCKET_META: tuple[tuple[BacktestBucketId, str, str], ...] = (
    ("Q1", "低估区", "≤ 25% 分位"),
    ("Q2", "中性偏低区", "25%–50% 分位"),
    ("Q3", "中性偏高区", "50%–75% 分位"),
    ("Q4", "高估区", "≥ 75% 分位"),
)

_INDUSTRY_ZH: dict[AShareIndustryKind, str] = {
    AShareIndustryKind.BANK: "银行",
    AShareIndustryKind.INSURER: "保险",
    AShareIndustryKind.SECURITIES: "券商",
    AShareIndustryKind.COMMODITY_CYCLICAL: "强周期",
    AShareIndustryKind.OTHER: "一般行业",
    AShareIndustryKind.UNKNOWN: "未分类",
}

_VENDOR_BASIS_NOTE = (
    "基于历史交易日估值数据的滚动回测，未使用未来交易日数据，但数据源历史修订政策尚未独立验证，"
    "仅作历史统计参考，不构成未来收益承诺。"
)


def _bucket_for_quantile(q: float) -> BacktestBucketId:
    if q <= 0.25:
        return "Q1"
    if q <= 0.50:
        return "Q2"
    if q < 0.75:
        return "Q3"
    return "Q4"


def _limit_threshold_for_ticker(ticker: str, company_name: str | None = None) -> float:
    upper = ticker.upper()
    m = re.search(r"(\d{6})", upper)
    code = m.group(1) if m else upper
    # Board limit rules take precedence over ST: BSE is 30%, STAR/ChiNext (including *ST) are 20%.
    if upper.endswith(".BJ") or upper.startswith("BJ") or code.startswith(("8", "4", "92")):
        return 0.285
    if code.startswith(("688", "689", "30")):
        return 0.19
    if company_name:
        clean_name = company_name.strip().upper().replace(" ", "")
        if re.match(r"^(?:\*?S?\*?ST|退市)", clean_name):
            return 0.047
    return 0.095


def _is_finite_positive(v: float | None) -> bool:
    return v is not None and math.isfinite(v) and v > 0.0


def _midrank_percentile(window: list[float], value: float) -> float:
    less = 0
    equal = 0
    for x in window:
        if x < value:
            less += 1
        elif x == value:
            equal += 1
    return (less + 0.5 * equal) / len(window)


def _linear_quantile(values: list[float], q: float) -> float:
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return s[lo] + frac * (s[hi] - s[lo])


def _select_metric_causally(
    *,
    requested: BacktestMetricRequest,
    industry_kind: AShareIndustryKind,
    aligned_vals: list[ValuationHistoryRow | None],
    warmup_start_idx: int,
    warmup_len: int,
) -> tuple[BacktestMetric, str]:
    if requested != "auto":
        return requested, f"按指定估值指标 {requested.upper()} 执行回测。"

    if is_a_share_financial_kind(industry_kind):
        kind_zh = _INDUSTRY_ZH.get(industry_kind, "金融")
        return (
            "pb_mrq",
            f"A 股金融板块（{kind_zh}，静态行业先验）默认采用 PB(MRQ) 进行历史分位回测。",
        )

    warmup_end = min(len(aligned_vals), warmup_start_idx + warmup_len)
    warmup_rows = [r for r in aligned_vals[warmup_start_idx:warmup_end] if r is not None]
    if not warmup_rows:
        return "pe_ttm", "预热期缺少有效估值行，默认尝试 PE(TTM)。"

    pos_pe = sum(1 for r in warmup_rows if _is_finite_positive(r.pe_ttm))
    pos_pb = sum(1 for r in warmup_rows if _is_finite_positive(r.pb_mrq))
    pe_coverage = pos_pe / len(warmup_rows)
    if pe_coverage < 0.70 and pos_pb > pos_pe:
        return (
            "pb_mrq",
            f"预热期前 {len(warmup_rows)} 个有效估值日内正 PE(TTM) 覆盖率仅 {pe_coverage * 100:.0f}%（<70%），"
            "仅依据预热期历史因果选定 PB(MRQ) 并全程固定。",
        )
    return (
        "pe_ttm",
        f"预热期前 {len(warmup_rows)} 个有效估值日内正 PE(TTM) 覆盖率 {pe_coverage * 100:.0f}%，因果选定 PE(TTM) 并全程固定。",
    )


def _metric_value(row: ValuationHistoryRow | None, metric: BacktestMetric) -> float | None:
    if row is None:
        return None
    raw = row.pe_ttm if metric == "pe_ttm" else row.pb_mrq
    return raw if _is_finite_positive(raw) else None


def _compute_sharpe(daily_navs: list[float], rf_annual: float = _SHARPE_RF_ANNUAL) -> float | None:
    if len(daily_navs) < 21:
        return None
    rf_daily = (1.0 + rf_annual) ** (1.0 / _TRADING_DAYS_PER_YEAR) - 1.0
    excess: list[float] = []
    for i in range(1, len(daily_navs)):
        prev = daily_navs[i - 1]
        curr = daily_navs[i]
        if prev <= 0 or curr <= 0:
            continue
        excess.append((curr / prev - 1.0) - rf_daily)
    if len(excess) < 20:
        return None
    stdev = statistics.stdev(excess)
    if stdev <= 1e-12:
        return None
    mean_ex = statistics.fmean(excess)
    return (mean_ex / stdev) * math.sqrt(_TRADING_DAYS_PER_YEAR)


def _compute_max_drawdown(daily_navs: list[float]) -> float:
    if not daily_navs:
        return 0.0
    peak = daily_navs[0]
    max_dd = 0.0
    for nav in daily_navs:
        if nav > peak:
            peak = nav
        if peak > 0:
            dd = nav / peak - 1.0
            if dd < max_dd:
                max_dd = dd
    return max_dd


def _annualized_return(start_d: date, end_d: date, total_return: float) -> float | None:
    days = (end_d - start_d).days
    if days < 30 or total_return <= -1.0:
        return None
    years = days / 365.25
    return (1.0 + total_return) ** (1.0 / years) - 1.0


def _downsample_curve(points: list[BacktestCurvePoint], max_points: int = _MAX_CURVE_POINTS) -> list[BacktestCurvePoint]:
    n = len(points)
    max_points = max(2, max_points)
    if n <= max_points:
        return points
    keep: set[int] = {0, n - 1}
    # Preserve exact position-transition sessions (and immediate predecessors) so
    # rendered holding bands and trade entry/exit dates never drift on downsampling.
    for i in range(1, n):
        if points[i].in_position != points[i - 1].in_position:
            if len(keep) < max_points:
                keep.add(i)
            if len(keep) < max_points:
                keep.add(i - 1)
    # Preserve material extrema on both strategy and buy-and-hold NAV curves
    strat_vals = [p.strategy_nav for p in points]
    bh_vals = [p.buy_hold_nav for p in points]
    for cand in (
        strat_vals.index(max(strat_vals)),
        strat_vals.index(min(strat_vals)),
        bh_vals.index(max(bh_vals)),
        bh_vals.index(min(bh_vals)),
    ):
        if len(keep) < max_points:
            keep.add(cand)

    remaining = max(0, max_points - len(keep))
    if remaining > 0:
        step = (n - 1) / (remaining + 1)
        for i in range(1, remaining + 1):
            keep.add(min(n - 1, max(0, int(round(i * step)))))
    ordered = sorted(keep)
    return [points[idx] for idx in ordered]


def _build_return_index(
    bars: Sequence[BacktestPriceBar],
    *,
    adjustment_basis: BacktestAdjustmentBasis,
    corporate_actions: Sequence[CorporateActionEvent],
) -> tuple[list[float], list[tuple[float, float]], BacktestAdjustmentBasis]:
    """Construct a multiplicative gross total-return index aligned 1:1 with ``bars``.

    When ``adjustment_basis == "raw"``, raw closes are combined with implemented
    ex-dividend cash distributions and stock-split/transfer ratios via:
        r_t = (raw_close_t * split_ratio_t + cash_div_t) / raw_close_{t-1} - 1
    avoiding EastMoney's additive QFQ dividend-subtraction distortion on high-yield
    A-share banks. Returns ``(tr_index, per_session_actions, effective_basis)``.
    """
    n = len(bars)
    if n == 0:
        return [], [], adjustment_basis
    per_session_actions: list[tuple[float, float]] = [(0.0, 1.0)] * n

    if adjustment_basis != "raw":
        return [b.close for b in bars], per_session_actions, adjustment_basis

    # Sort valid implemented corporate actions by ex_dividend_date
    sorted_actions = sorted(
        (
            ev
            for ev in corporate_actions
            if math.isfinite(ev.cash_dividend_per_share)
            and ev.cash_dividend_per_share >= 0.0
            and math.isfinite(ev.split_ratio)
            and ev.split_ratio > 0.0
        ),
        key=lambda ev: ev.ex_dividend_date,
    )

    tr_index: list[float] = [bars[0].close]
    action_ptr = 0
    # Skip actions strictly on or before bars[0]
    while action_ptr < len(sorted_actions) and sorted_actions[action_ptr].ex_dividend_date <= bars[0].trade_date:
        action_ptr += 1

    for t in range(1, n):
        prev_d = bars[t - 1].trade_date
        curr_d = bars[t].trade_date
        cash_div = 0.0
        split_ratio = 1.0
        while action_ptr < len(sorted_actions) and sorted_actions[action_ptr].ex_dividend_date <= curr_d:
            ev = sorted_actions[action_ptr]
            if ev.ex_dividend_date > prev_d:
                cash_div += ev.cash_dividend_per_share
                split_ratio *= ev.split_ratio
            action_ptr += 1
        per_session_actions[t] = (cash_div, split_ratio)
        prev_c = bars[t - 1].close
        curr_c = bars[t].close
        ret_t = ((curr_c * split_ratio + cash_div) / prev_c - 1.0) if prev_c > 0 else 0.0
        if not math.isfinite(ret_t) or ret_t <= -0.99:
            ret_t = max(-0.99, curr_c / prev_c - 1.0) if prev_c > 0 else 0.0
        tr_index.append(tr_index[-1] * (1.0 + ret_t))

    return tr_index, per_session_actions, "total_return"


def compute_valuation_backtest(
    *,
    ticker: str,
    price_bars: Sequence[BacktestPriceBar],
    valuation_rows: Sequence[ValuationHistoryRow],
    metric_requested: BacktestMetricRequest = "auto",
    requested_years: int = 5,
    eval_start_date: date | None = None,
    industry_kind: AShareIndustryKind = AShareIndustryKind.UNKNOWN,
    board_name: str | None = None,
    company_name: str | None = None,
    data_basis: BacktestDataBasis = "vendor_historical",
    adjustment_basis: BacktestAdjustmentBasis = "qfq",
    price_source: str | None = None,
    valuation_source: str | None = None,
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
    min_warmup_days: int = _DEFAULT_MIN_WARMUP_DAYS,
    corporate_actions: Sequence[CorporateActionEvent] = (),
    extra_warnings: Sequence[str] = (),
) -> ValuationBacktestResult:
    """Run strictly causal historical valuation quantile + timing backtest."""
    min_warmup_days = max(1, int(min_warmup_days))
    lookback_days = max(min_warmup_days, int(lookback_days))
    warnings: list[str] = list(extra_warnings)
    cost_assumptions = {
        "buy_cost_bps": round(_BUY_COST_RATE * 10_000, 2),
        "sell_cost_bps": round(_SELL_COST_RATE * 10_000, 2),
        "cash_yield_pct": 0.0,
        "sharpe_rf_pct": round(_SHARPE_RF_ANNUAL * 100.0, 2),
        "execution_note": "T 日收盘确认分位信号，T+1 日收盘执行（满足 A 股 T+1 卖出约束）；期末持仓按市值结算。",
        "limit_rule_note": "基于日线 OHLC 近似识别单向一字涨跌停（涨停阻断买入、跌停阻断卖出），未含最小佣金/整手与流动性冲击。",
    }

    def _unavailable(reason: str) -> ValuationBacktestResult:
        all_warn = [*warnings, reason] if reason not in warnings else list(warnings)
        return ValuationBacktestResult(
            available=False,
            ticker=ticker,
            metric_requested=metric_requested,
            metric_used=None,
            metric_selection_reason=reason,
            data_basis="unavailable",
            data_basis_note=reason,
            adjustment_basis=adjustment_basis,
            price_source=price_source,
            valuation_source=valuation_source,
            board_name=board_name,
            industry_kind=industry_kind.value,
            requested_years=requested_years,
            lookback_days=lookback_days,
            min_warmup_days=min_warmup_days,
            total_trading_days=len(price_bars),
            cost_assumptions=cost_assumptions,
            warnings=all_warn,
        )

    if adjustment_basis == "mixed":
        return _unavailable("行情序列混杂了前复权与未复权分段，已中止回测以避免收益率失真。")

    # Filter & sort bars ascending on valid positive closes
    bars_by_date: dict[date, BacktestPriceBar] = {}
    dropped_non_pos = 0
    for bar in price_bars:
        if not math.isfinite(bar.close) or bar.close <= 0:
            dropped_non_pos += 1
            continue
        bars_by_date[bar.trade_date] = bar
    if dropped_non_pos:
        warnings.append(f"跳过 {dropped_non_pos} 条非正或无效收盘价记录。")
    bars = [bars_by_date[d] for d in sorted(bars_by_date)]

    if len(bars) <= min_warmup_days + 20:
        return _unavailable(
            f"有效历史交易日仅 {len(bars)} 天，不足回测最低预热要求（>{min_warmup_days + 20} 天）。"
        )

    if adjustment_basis == "raw" and not corporate_actions:
        warnings.append("行情为未复权日线（raw），未获取到已实施分红送转记录，历史收益未计入分红复权。")
    elif adjustment_basis == "unknown":
        warnings.append("行情复权口径未知，收益率仅供参考。")

    # Map valuation rows onto exact trading-session dates without deleting price sessions
    val_by_date: dict[date, ValuationHistoryRow] = {}
    for row in valuation_rows:
        val_by_date[row.trade_date] = row

    aligned_vals: list[ValuationHistoryRow | None] = [val_by_date.get(b.trade_date) for b in bars]
    first_val_idx = next((i for i, r in enumerate(aligned_vals) if r is not None), None)
    if first_val_idx is None:
        return _unavailable("历史估值记录与行情交易日无重叠，无法计算历史分位。")

    # Prefix-invariant causal metric selection: inspect ONLY the first min_warmup_days
    # sessions starting from the earliest overlapping valuation bar.
    metric_used, selection_reason = _select_metric_causally(
        requested=metric_requested,
        industry_kind=industry_kind,
        aligned_vals=aligned_vals,
        warmup_start_idx=first_val_idx,
        warmup_len=min_warmup_days,
    )

    multiples: list[float | None] = [_metric_value(r, metric_used) for r in aligned_vals]

    # Compute strictly causal midrank rolling percentiles W_t = {m_s : max(0, t-L) <= s < t, m_s > 0}
    quantiles: list[float | None] = [None] * len(bars)
    first_valid_q_idx: int | None = None
    for t in range(min_warmup_days, len(bars)):
        m_t = multiples[t]
        if m_t is None:
            continue
        start_w = max(0, t - lookback_days)
        window = [m for m in multiples[start_w:t] if m is not None]
        if len(window) < min_warmup_days:
            continue
        quantiles[t] = _midrank_percentile(window, m_t)
        if first_valid_q_idx is None:
            first_valid_q_idx = t

    if first_valid_q_idx is None:
        metric_name = "PE(TTM)" if metric_used == "pe_ttm" else "PB(MRQ)"
        return _unavailable(
            f"有效正 {metric_name} 历史样本不足 {min_warmup_days} 个交易日，无法建立可靠滚动分位窗口。"
        )

    # Honor requested evaluation start date unconditionally (never silently fall back
    # to an older historical span when too few observations remain in the requested period).
    first_eval_idx = first_valid_q_idx
    if eval_start_date is not None:
        target_idx = next(
            (i for i in range(first_valid_q_idx, len(bars)) if bars[i].trade_date >= eval_start_date),
            None,
        )
        if target_idx is None:
            metric_name = "PE(TTM)" if metric_used == "pe_ttm" else "PB(MRQ)"
            return _unavailable(
                f"请求的评估起始日（{eval_start_date.isoformat()}）之后无有效 {metric_name} 交易日数据。"
            )
        first_eval_idx = target_idx

    valid_eval_q_count = sum(1 for q in quantiles[first_eval_idx:] if q is not None)
    if (len(bars) - first_eval_idx) < 20 or valid_eval_q_count < 20:
        metric_name = "PE(TTM)" if metric_used == "pe_ttm" else "PB(MRQ)"
        return _unavailable(
            f"评估区间内有效正 {metric_name} 分位交易日仅 {valid_eval_q_count} 天，不足最低统计要求（20 天）。"
        )

    evaluated_days = len(bars) - first_eval_idx
    actual_eval_start_date = bars[first_eval_idx].trade_date
    eval_end_date = bars[-1].trade_date

    tr_index, session_actions, effective_adjustment_basis = _build_return_index(
        bars,
        adjustment_basis=adjustment_basis,
        corporate_actions=corporate_actions,
    )
    if effective_adjustment_basis == "qfq" and price_source in ("eastmoney", "tencent"):
        warnings.append(
            "当前回测回退使用前复权（qfq）序列；对高股息标的，加法前复权可能轻微扭曲历史收益与最大回撤。"
        )

    # Check freshness alignment between valuation series and price series
    latest_val_idx = next((i for i in range(len(bars) - 1, -1, -1) if aligned_vals[i] is not None), None)
    val_as_of_date = bars[latest_val_idx].trade_date if latest_val_idx is not None else None
    val_stale_gap = (len(bars) - 1 - latest_val_idx) if latest_val_idx is not None else 999
    if val_stale_gap > 10:
        warnings.append(
            f"最新历史估值日期（{val_as_of_date}）落后于最新行情日期（{eval_end_date}）{val_stale_gap} 个交易日，已暂停当前估值区间结论。"
        )

    # ── Block 1: Historical Quantile Bucket Forward-Return Distributions ───────
    # Pre-collect forward returns by bucket and horizon across 3 sample definitions:
    # (1) daily, (2) monthly (20-session stride), (3) non-overlapping (horizon stride).
    bucket_daily: dict[tuple[BacktestBucketId, int], list[float]] = {}
    bucket_monthly: dict[tuple[BacktestBucketId, int], list[float]] = {}
    bucket_non_overlap: dict[tuple[BacktestBucketId, int], list[float]] = {}
    for b_id, _, _ in _BUCKET_META:
        for h in _HORIZONS:
            bucket_daily[(b_id, h)] = []
            bucket_monthly[(b_id, h)] = []
            bucket_non_overlap[(b_id, h)] = []

    n_bars = len(bars)
    for t in range(first_eval_idx, n_bars):
        q_t = quantiles[t]
        if q_t is None:
            continue
        b_id = _bucket_for_quantile(q_t)
        tr_t = tr_index[t]
        if tr_t <= 0:
            continue
        rel_idx = t - first_eval_idx
        for h in _HORIZONS:
            if t + h >= n_bars:
                continue  # exclude right-censored tails
            fwd_ret = tr_index[t + h] / tr_t - 1.0
            bucket_daily[(b_id, h)].append(fwd_ret)
            if rel_idx % _MONTHLY_STRIDE == 0:
                bucket_monthly[(b_id, h)].append(fwd_ret)
            if rel_idx % h == 0:
                bucket_non_overlap[(b_id, h)].append(fwd_ret)

    buckets_out: list[QuantileBucketStats] = []
    for b_id, b_label, r_label in _BUCKET_META:
        h_stats: list[BucketHorizonStats] = []
        for h in _HORIZONS:
            d_rets = bucket_daily[(b_id, h)]
            m_rets = bucket_monthly[(b_id, h)]
            no_rets = bucket_non_overlap[(b_id, h)]
            pos_m = sum(1 for r in m_rets if r > 0.0)
            pos_no = sum(1 for r in no_rets if r > 0.0)
            h_stats.append(
                BucketHorizonStats(
                    horizon_days=h,
                    daily_observations=len(d_rets),
                    monthly_sampled_observations=len(m_rets),
                    non_overlapping_observations=len(no_rets),
                    positive_count_monthly=pos_m,
                    positive_count_non_overlapping=pos_no,
                    win_rate_monthly=(pos_m / len(m_rets)) if m_rets else None,
                    win_rate_non_overlapping=(pos_no / len(no_rets)) if no_rets else None,
                    median_return_monthly=statistics.median(m_rets) if m_rets else None,
                    mean_return_monthly=statistics.fmean(m_rets) if m_rets else None,
                    p10_return_monthly=(
                        _linear_quantile(m_rets, 0.10) if len(m_rets) >= _MIN_P10_SAMPLES else None
                    ),
                    median_return_non_overlapping=statistics.median(no_rets) if no_rets else None,
                )
            )
        buckets_out.append(
            QuantileBucketStats(bucket=b_id, label=b_label, range_label=r_label, horizons=h_stats)
        )

    # ── Block 2: Causal T+1 Valuation Timing Strategy vs Buy & Hold ──────────
    limit_thr = _limit_threshold_for_ticker(ticker, company_name)
    strat_nav = 1.0
    bh_nav = 1.0 - _BUY_COST_RATE  # matched initial entry cost at first_eval_idx close
    in_pos = False
    entry_idx: int | None = None
    entry_price_net: float | None = None
    pending_order: str | None = None  # "BUY" | "SELL" | None

    days_in_pos = 0
    trade_returns: list[float] = []
    strat_navs: list[float] = []
    bh_navs: list[float] = []
    curve_full: list[BacktestCurvePoint] = []

    for t in range(first_eval_idx, n_bars):
        bar = bars[t]
        prev_bar = bars[t - 1] if t > 0 else None

        # Mark-to-market daily return on the multiplicative total-return index
        if t > first_eval_idx and tr_index[t - 1] > 0:
            ret_day = tr_index[t] / tr_index[t - 1] - 1.0
            bh_nav *= 1.0 + ret_day
            if in_pos:
                strat_nav *= 1.0 + ret_day

        # Execute pending T+1 order at session t close (respecting single-direction approx limit-lock)
        if pending_order is not None:
            locked_up = False
            locked_down = False
            if (
                prev_bar is not None
                and prev_bar.close > 0
                and bar.high is not None
                and bar.low is not None
                and bar.high == bar.low == bar.close
            ):
                cash_div_t, split_t = session_actions[t]
                ref_prev = (
                    (prev_bar.close - cash_div_t) / split_t
                    if effective_adjustment_basis == "total_return" and split_t > 0
                    else prev_bar.close
                )
                day_chg = (bar.close / ref_prev - 1.0) if ref_prev > 0 else 0.0
                if day_chg >= limit_thr:
                    locked_up = True
                elif day_chg <= -limit_thr:
                    locked_down = True

            if pending_order == "BUY" and not in_pos and not locked_up:
                strat_nav *= 1.0 - _BUY_COST_RATE
                in_pos = True
                entry_idx = t
                entry_price_net = tr_index[t] / (1.0 - _BUY_COST_RATE)
                pending_order = None
            elif (
                pending_order == "SELL"
                and in_pos
                and entry_idx is not None
                and t > entry_idx  # explicit A-share T+1 constraint
                and not locked_down
            ):
                strat_nav *= 1.0 - _SELL_COST_RATE
                if entry_price_net and entry_price_net > 0:
                    exit_price_net = tr_index[t] * (1.0 - _SELL_COST_RATE)
                    trade_returns.append(exit_price_net / entry_price_net - 1.0)
                in_pos = False
                entry_idx = None
                entry_price_net = None
                pending_order = None

        if in_pos:
            days_in_pos += 1

        # Generate or cancel signal for t+1 strictly from session t's causal quantile
        q_t = quantiles[t]
        if q_t is not None:
            if not in_pos:
                if q_t <= 0.25:
                    pending_order = "BUY"
                elif pending_order == "BUY":
                    pending_order = None
            else:
                if q_t >= 0.75:
                    pending_order = "SELL"
                elif pending_order == "SELL":
                    pending_order = None
        else:
            # Never carry a stale deferred order across missing-valuation / negative-PE sessions
            pending_order = None

        strat_navs.append(strat_nav)
        bh_navs.append(bh_nav)
        curve_full.append(
            BacktestCurvePoint(
                trade_date=bar.trade_date.isoformat(),
                strategy_nav=round(strat_nav, 4),
                buy_hold_nav=round(bh_nav, 4),
                quantile=round(q_t, 4) if q_t is not None else None,
                multiple=round(multiples[t], 3) if multiples[t] is not None else None,
                in_position=in_pos,
                session_index=t - first_eval_idx,
            )
        )

    strat_total = strat_navs[-1] / 1.0 - 1.0
    bh_total = bh_navs[-1] / 1.0 - 1.0
    strat_mdd = _compute_max_drawdown(strat_navs)
    bh_mdd = _compute_max_drawdown(bh_navs)

    strategy_metrics = StrategyMetrics(
        total_return=strat_total,
        annualized_return=_annualized_return(actual_eval_start_date, eval_end_date, strat_total),
        max_drawdown=strat_mdd,
        sharpe_ratio=_compute_sharpe(strat_navs),
        time_in_market_pct=days_in_pos / evaluated_days if evaluated_days > 0 else 0.0,
        completed_trades=len(trade_returns),
        trade_win_rate=(
            sum(1 for r in trade_returns if r > 0.0) / len(trade_returns) if trade_returns else None
        ),
        open_position_at_end=in_pos,
    )
    bh_metrics = StrategyMetrics(
        total_return=bh_total,
        annualized_return=_annualized_return(actual_eval_start_date, eval_end_date, bh_total),
        max_drawdown=bh_mdd,
        sharpe_ratio=_compute_sharpe(bh_navs),
        time_in_market_pct=1.0,
        completed_trades=0,
        trade_win_rate=None,
        open_position_at_end=True,
    )

    # Current zone summary (omitted if valuation is stale > 10 trading days or current multiple invalid)
    current_mult: float | None = None
    current_q: float | None = None
    current_bucket: BacktestBucketId | None = None
    zone_summary = ""
    if val_stale_gap <= 10 and latest_val_idx is not None:
        current_mult = multiples[latest_val_idx]
        current_q = quantiles[latest_val_idx]
        if current_mult is None:
            metric_name = "PE(TTM)" if metric_used == "pe_ttm" else "PB(MRQ)"
            warnings.append(
                f"最新交易日（{val_as_of_date}）{metric_name} 为非正值或缺失，已暂停当前估值分位定位。"
            )
        if current_q is not None:
            current_bucket = _bucket_for_quantile(current_q)
            b_obj = next((b for b in buckets_out if b.bucket == current_bucket), None)
            if b_obj is not None:
                h120 = next((h for h in b_obj.horizons if h.horizon_days == 120), None)
                h250 = next((h for h in b_obj.horizons if h.horizon_days == 250), None)
                parts: list[str] = [
                    f"当前处于 {b_obj.label}（{b_obj.bucket}，滚动分位 {current_q * 100:.1f}%）。"
                ]
                if h120 and h120.monthly_sampled_observations > 0 and h120.median_return_monthly is not None:
                    parts.append(
                        f"历史上该区间持有 120 交易日（约半年）月度观察 {h120.monthly_sampled_observations} 次"
                        f"（其中互不重叠窗口 {h120.non_overlapping_observations} 个），"
                        f"月度胜率 {(h120.win_rate_monthly or 0) * 100:.0f}%、中位收益 {h120.median_return_monthly * 100:+.1f}%。"
                    )
                if h250 and h250.monthly_sampled_observations > 0 and h250.median_return_monthly is not None:
                    note_sparse = (
                        "样本有限，请谨慎解读。"
                        if h250.non_overlapping_observations < 4
                        else ""
                    )
                    parts.append(
                        f"持有 250 交易日（约一年）月度观察 {h250.monthly_sampled_observations} 次"
                        f"（仅 {h250.non_overlapping_observations} 个互不重叠窗口），"
                        f"月度胜率 {(h250.win_rate_monthly or 0) * 100:.0f}%、中位收益 {h250.median_return_monthly * 100:+.1f}%。{note_sparse}"
                    )
                zone_summary = "".join(parts)

    if strategy_metrics.completed_trades < 3:
        warnings.append(
            f"评估期内仅完成 {strategy_metrics.completed_trades} 笔完整择时交易"
            f"{'（期末仍持仓）' if strategy_metrics.open_position_at_end else ''}，"
            "交易胜率与超额收益样本量偏小，统计外推需谨慎。"
        )
    if current_bucket is not None:
        curr_b_obj = next((b for b in buckets_out if b.bucket == current_bucket), None)
        curr_h250 = (
            next((h for h in curr_b_obj.horizons if h.horizon_days == 250), None)
            if curr_b_obj is not None
            else None
        )
        if curr_h250 is not None and curr_h250.non_overlapping_observations < 3:
            warnings.append(
                f"当前分位区间（{current_bucket}）250 日持有期独立非重叠窗口仅 "
                f"{curr_h250.non_overlapping_observations} 个，后验收益点估计对采样起点敏感。"
            )

    return ValuationBacktestResult(
        available=True,
        ticker=ticker,
        metric_requested=metric_requested,
        metric_used=metric_used,
        metric_selection_reason=selection_reason,
        data_basis=data_basis,
        data_basis_note=_VENDOR_BASIS_NOTE if data_basis == "vendor_historical" else "",
        adjustment_basis=effective_adjustment_basis,
        price_source=price_source,
        valuation_source=valuation_source,
        board_name=board_name,
        industry_kind=industry_kind.value,
        requested_years=requested_years,
        lookback_days=lookback_days,
        min_warmup_days=min_warmup_days,
        evaluation_start=actual_eval_start_date.isoformat(),
        evaluation_end=eval_end_date.isoformat(),
        valuation_as_of=val_as_of_date.isoformat() if val_as_of_date else None,
        return_series_end=eval_end_date.isoformat(),
        total_trading_days=len(bars),
        evaluated_days=evaluated_days,
        current_multiple=round(current_mult, 3) if current_mult is not None else None,
        current_quantile=round(current_q, 4) if current_q is not None else None,
        current_bucket=current_bucket,
        current_zone_summary=zone_summary,
        buckets=buckets_out,
        strategy=strategy_metrics,
        buy_hold=bh_metrics,
        excess_return_vs_bh=strat_total - bh_total,
        drawdown_reduction_vs_bh=strat_mdd - bh_mdd,  # positive = smaller drawdown than B&H
        cost_assumptions=cost_assumptions,
        curve=_downsample_curve(curve_full, _MAX_CURVE_POINTS),
        warnings=warnings,
    )
