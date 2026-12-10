"""Research and execution engine. No web/UI dependencies."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass
class Order:
    symbol: str
    target_quantity: float
    reason: str


@dataclass
class PortfolioState:
    cash: float
    positions: dict[str, float]
    equity: float


@dataclass
class StrategyContext:
    decision_time: pd.Timestamp
    histories: dict[str, pd.DataFrame]
    portfolio: PortfolioState


class Strategy:
    """Local Python strategy contract; histories end at decision_time."""

    name = "custom"

    def on_bar(self, context: StrategyContext) -> list[Order]:
        raise NotImplementedError


def _utc(value: Any, timezone: str = "UTC") -> pd.Timestamp | None:
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(timezone, ambiguous="raise", nonexistent="shift_forward")
    return stamp.tz_convert("UTC")


def _transform(values: pd.Series, name: str) -> pd.Series:
    values = pd.to_numeric(values, errors="coerce")
    if name == "level":
        return values
    if name == "change":
        return values.diff()
    if name in ("pct_change", "returns"):
        return values.pct_change(fill_method=None)
    raise ValueError(f"Unsupported transformation: {name}")


def _prepare_market(market: pd.DataFrame, timezone: str) -> pd.DataFrame:
    frame = market.copy()
    if "date" not in frame:
        raise ValueError("Market data must contain a date column.")
    if "close" not in frame:
        if "value" not in frame:
            raise ValueError("Market data must contain close or value prices.")
        frame["close"] = frame["value"]
    if "open" not in frame:
        frame["open"] = frame["close"]
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.date
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame = frame.dropna(subset=["date", "open", "close"]).sort_values("date")
    frame = frame.drop_duplicates("date", keep="last").reset_index(drop=True)
    sessions = {
        "America/New_York": ((9, 30), (16, 0)),
        "Asia/Tokyo": ((9, 0), (15, 0)),
        "Asia/Seoul": ((9, 0), (15, 30)),
        "Asia/Singapore": ((9, 0), (17, 0)),
    }
    (open_hour, open_minute), (close_hour, close_minute) = sessions.get(timezone, ((9, 30), (16, 0)))
    frame["open_time"] = frame["date"].map(
        lambda day: pd.Timestamp(day).tz_localize(timezone).replace(hour=open_hour, minute=open_minute).tz_convert("UTC")
    )
    frame["close_time"] = frame["date"].map(
        lambda day: pd.Timestamp(day).tz_localize(timezone).replace(hour=close_hour, minute=close_minute).tz_convert("UTC")
    )
    if frame.empty:
        raise ValueError("Market data has no usable price rows.")
    return frame


def _prepare_signal(signal: pd.DataFrame, timezone: str) -> pd.DataFrame:
    frame = signal.copy()
    if "date" not in frame or "value" not in frame:
        raise ValueError("Signal data must contain date and value columns.")
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    if "released_at" not in frame:
        frame["released_at"] = pd.NaT
    release_values, assumption_flags = [], []
    for observation, released in zip(frame["date"], frame["released_at"]):
        release_ts = _utc(released, timezone)
        assumed = release_ts is None
        if assumed and not pd.isna(observation):
            # Unknown release histories are assumed available at observation-date end.
            release_ts = _utc(pd.Timestamp(observation).replace(hour=23, minute=59, second=59), timezone)
        release_values.append(release_ts)
        assumption_flags.append(assumed)
    frame["release_ts"] = pd.Series(release_values, dtype=object)
    frame["availability_assumed"] = assumption_flags
    frame = frame.dropna(subset=["date", "value"]).sort_values(["release_ts", "date"])
    frame = frame.drop_duplicates(["date", "release_ts"], keep="last").reset_index(drop=True)
    return frame


def _eligible_session(market: pd.DataFrame, release_ts: pd.Timestamp) -> int | None:
    eligible = np.flatnonzero(market["open_time"].map(lambda x: x > release_ts).to_numpy())
    return int(eligible[0]) if len(eligible) else None


def _events(signal: pd.DataFrame, transformation: str) -> pd.DataFrame:
    frame = signal.copy().sort_values(["release_ts", "date"]).reset_index(drop=True)
    # Transformations are computed in release order, so an unreleased earlier observation cannot leak.
    frame["transformed"] = _transform(frame["value"], transformation)
    return frame


def _correlation(left: list[float], right: list[float]) -> dict[str, float | int | None]:
    pairs = pd.DataFrame({"x": left, "y": right}).dropna()
    n = len(pairs)
    if n < 2:
        return {"pearson": None, "spearman": None, "n": n, "hac_se": None}
    pearson = _finite(pairs["x"].corr(pairs["y"]))
    spearman = _finite(pairs["x"].rank(method="average").corr(pairs["y"].rank(method="average")))
    x_std, y_std = pairs["x"].std(ddof=1), pairs["y"].std(ddof=1)
    if not math.isfinite(float(x_std)) or x_std == 0:
        x_std = 1
    if not math.isfinite(float(y_std)) or y_std == 0:
        y_std = 1
    products = ((pairs["x"] - pairs["x"].mean()) / x_std) * ((pairs["y"] - pairs["y"].mean()) / y_std)
    centered = products.to_numpy() - products.mean()
    lag_count = min(max(0, int(math.sqrt(n))), n - 1)
    variance = float(np.dot(centered, centered) / n)
    for lag in range(1, lag_count + 1):
        weight = 1 - lag / (lag_count + 1)
        covariance = float(np.dot(centered[lag:], centered[:-lag]) / n)
        variance += 2 * weight * covariance
    return {
        "pearson": pearson,
        "spearman": spearman,
        "n": n,
        "hac_se": _finite(math.sqrt(max(variance, 0) / n)),
    }


def analyze(
    signal: pd.DataFrame,
    market: pd.DataFrame,
    settings: dict[str, Any],
    timezone: str = "America/New_York",
    signal_timezone: str | None = None,
) -> dict[str, Any]:
    """Pair one signal release with one forward market outcome; each release counts once."""
    all_bars = _prepare_market(market, timezone)
    releases = _events(_prepare_signal(signal, signal_timezone or timezone), settings.get("signal_transform", "level"))
    horizon = max(1, int(settings.get("horizon", 1)))
    lag = int(settings.get("lag", 0))
    target_transform = settings.get("target_transform", "returns")
    start_date, end_date = settings.get("start_date"), settings.get("end_date")
    market_mask = pd.Series(True, index=all_bars.index)
    if start_date:
        market_mask &= all_bars["date"].astype(str) >= str(start_date)
    if end_date:
        market_mask &= all_bars["date"].astype(str) <= str(end_date)
    bars = all_bars.loc[market_mask].reset_index(drop=True)
    signal_mask = pd.Series(True, index=releases.index)
    if start_date:
        signal_mask &= releases["date"].dt.date.astype(str) >= str(start_date)
    if end_date:
        signal_mask &= releases["date"].dt.date.astype(str) <= str(end_date)
    releases = releases.loc[signal_mask].reset_index(drop=True)
    if bars.empty:
        raise ValueError("No market sessions fall within the selected research date range.")
    pairs: list[dict[str, Any]] = []
    for row in releases.itertuples():
        if pd.isna(row.transformed):
            continue
        observation_date = row.date.date().isoformat()
        if start_date and observation_date < str(start_date):
            continue
        if end_date and observation_date > str(end_date):
            continue
        eligible = _eligible_session(bars, row.release_ts)
        if eligible is None:
            continue
        start = eligible + lag
        end = start + horizon - 1
        if start < 0 or end >= len(bars):
            continue
        prior_close = bars.loc[start, "close"] if start == 0 else bars.loc[start - 1, "close"]
        end_close = bars.loc[end, "close"]
        if not prior_close:
            continue
        if target_transform in ("returns", "pct_change"):
            target_value = end_close / prior_close - 1
        elif target_transform == "change":
            target_value = end_close - prior_close
        elif target_transform == "level":
            target_value = end_close
        else:
            raise ValueError(f"Unsupported target transformation: {target_transform}")
        pairs.append(
            {
                "observation_date": observation_date,
                "released_at": row.release_ts.isoformat(),
                "availability_assumed": bool(row.availability_assumed),
                "signal": float(row.transformed),
                "target": float(target_value),
                "target_start": str(bars.loc[start, "date"]),
                "target_end": str(bars.loc[end, "date"]),
            }
        )
    stats = _correlation([p["signal"] for p in pairs], [p["target"] for p in pairs])
    window = max(2, int(settings.get("rolling_window", 6)))
    rolling = []
    for i in range(len(pairs)):
        subset = pairs[max(0, i - window + 1) : i + 1]
        if len(subset) >= 2:
            value = pd.Series([p["signal"] for p in subset]).corr(pd.Series([p["target"] for p in subset]))
            rolling.append({"observation_date": subset[-1]["observation_date"], "correlation": _finite(value)})
    lag_view = []
    for offset in range(-6, 7):
        lag_pairs = []
        for row in releases.itertuples():
            if pd.isna(row.transformed):
                continue
            eligible = _eligible_session(bars, row.release_ts)
            if eligible is None:
                continue
            start = eligible + offset
            end = start + horizon - 1
            if start < 0 or end >= len(bars):
                continue
            previous = bars.loc[start - 1, "close"] if start else bars.loc[start, "close"]
            if previous:
                lag_pairs.append((float(row.transformed), float(bars.loc[end, "close"] / previous - 1)))
        corr = _correlation([x for x, _ in lag_pairs], [y for _, y in lag_pairs])
        lag_view.append({"lag": offset, "pearson": corr["pearson"], "n": corr["n"]})
    signal_values = [p["signal"] for p in pairs]
    persistence = None
    if len(signal_values) > 2:
        persistence = _finite(pd.Series(signal_values).autocorr(lag=1))
    return {
        "pairs": pairs,
        "correlation": stats,
        "rolling": rolling,
        "lag_view": lag_view,
        "effective_n": len(pairs),
        "horizon": horizon,
        "lag": lag,
        "lag_description": (
            f"Start the {horizon}-session market return {abs(lag)} session(s) "
            + ("before" if lag < 0 else "after")
            + " the first market open after publication."
            if lag
            else f"Measure the {horizon}-session market return from the first market open after publication."
        ),
        "flags": {
            "small_sample": len(pairs) < 30,
            "overlapping_forward_returns": horizon > 1,
            "signal_persistence_lag1": persistence,
            "multiple_testing_warning": True,
            "lookahead_lags_in_view": True,
        },
    }


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _metrics(equity: pd.Series, trades: list[dict[str, Any]], initial: float, risk_free_rate: float) -> dict[str, Any]:
    returns = equity.pct_change().dropna()
    annual_return = (float(equity.iloc[-1]) / initial) ** (252 / max(1, len(equity) - 1)) - 1
    volatility = float(returns.std(ddof=1) * math.sqrt(252)) if len(returns) > 1 else 0.0
    daily_rf = (1 + risk_free_rate) ** (1 / 252) - 1
    sharpe = float((returns.mean() - daily_rf) / returns.std(ddof=1) * math.sqrt(252)) if len(returns) > 1 and returns.std(ddof=1) else 0.0
    peak = equity.cummax()
    turnover = sum(t["quantity"] * t["fill_price"] for t in trades) / initial
    return {
        "ending_equity": float(equity.iloc[-1]),
        "annualized_return": annual_return,
        "annualized_volatility": volatility,
        "sharpe_ratio": sharpe,
        "risk_free_rate": risk_free_rate,
        "sharpe_annualization": 252,
        "maximum_drawdown": float((equity / peak - 1).min()),
        "turnover": turnover,
        "total_costs": sum(t["fees"] + t["slippage_cost"] for t in trades),
        "trade_count": len(trades),
    }


def run_backtest(
    signal: pd.DataFrame,
    market: pd.DataFrame,
    settings: dict[str, Any],
    timezone: str = "America/New_York",
    custom_strategy: Strategy | None = None,
    signal_timezone: str | None = None,
) -> dict[str, Any]:
    """Run a deterministic single-asset, daily-bar simulation with next-open fills."""
    all_bars = _prepare_market(market, timezone)
    releases = _events(_prepare_signal(signal, signal_timezone or timezone), settings.get("signal_transform", "change"))
    strategy = settings.get("strategy", "external_signal")
    start_date, end_date = settings.get("start_date"), settings.get("end_date")
    window = max(2, int(settings.get("moving_average_window", 5)))
    backtest_start_reason = "user-selected start date" if start_date else "first available target session"
    if not start_date and strategy == "external_signal":
        usable = releases.loc[releases["transformed"].notna()]
        first_session = next(
            (_eligible_session(all_bars, row.release_ts) for row in usable.itertuples()
             if _eligible_session(all_bars, row.release_ts) is not None),
            None,
        )
        if first_session is None:
            raise ValueError("No transformed, released signal observation overlaps the available market sessions.")
        start_date = str(all_bars.loc[first_session, "date"])
        backtest_start_reason = "first eligible market session after the first usable released/transformed signal"
    elif not start_date and strategy == "moving_average":
        if len(all_bars) <= window:
            raise ValueError("The target series is too short for the moving-average warm-up window.")
        start_date = str(all_bars.loc[window, "date"])
        backtest_start_reason = f"first executable session after {window}-session moving-average warm-up"
    mask = pd.Series(True, index=all_bars.index)
    if start_date:
        mask &= all_bars["date"].astype(str) >= str(start_date)
    if end_date:
        mask &= all_bars["date"].astype(str) <= str(end_date)
    bars = all_bars.loc[mask].reset_index(drop=True)
    if bars.empty:
        raise ValueError("No market sessions fall within the selected date range.")
    initial = float(settings.get("initial_cash", 10000))
    quantity = float(settings.get("fixed_quantity", 1))
    fee_bps = float(settings.get("fee_bps", 0))
    slippage_bps = float(settings.get("slippage_bps", 0))
    risk_free = float(settings.get("risk_free_rate", 0))
    allow_short = bool(settings.get("allow_short", False))
    threshold = float(settings.get("threshold", 0))
    threshold_mode = settings.get("threshold_mode", "manual")
    if strategy == "external_signal" and threshold_mode == "training_median":
        cutoff = settings.get("in_sample_end")
        if not cutoff:
            raise ValueError("Set the in-sample end date to fit a threshold on training data.")
        training_cutoff = _utc(pd.Timestamp(cutoff).replace(hour=23, minute=59, second=59), timezone)
        training_values = releases.loc[
            (releases["date"].dt.date.astype(str) <= str(cutoff))
            & (releases["release_ts"] <= training_cutoff)
            & releases["transformed"].notna(),
            "transformed",
        ]
        if training_values.empty:
            raise ValueError("There are no released signal observations in the training period to fit a threshold.")
        threshold = float(training_values.median())
    if initial <= 0 or quantity <= 0 or fee_bps < 0 or slippage_bps < 0:
        raise ValueError("Cash and fixed quantity must be positive; fees and slippage cannot be negative.")
    actions: dict[int, list[dict[str, Any]]] = {}
    if strategy == "external_signal":
        for release_index, row in enumerate(releases.itertuples()):
            if pd.isna(row.transformed):
                continue
            signal_value = float(row.transformed)
            score = signal_value
            row_threshold = threshold
            if settings.get("walk_forward", False):
                prior_values = releases.iloc[:release_index]["transformed"].dropna()
                if prior_values.empty:
                    continue
                row_threshold = float(prior_values.median())
            target_quantity = quantity if score > row_threshold else (-quantity if allow_short and score < -row_threshold else 0)
            session = _eligible_session(bars, row.release_ts)
            if session is None:
                continue
            # If sparse market rows make several releases eligible at one open, only the newest state is actionable.
            actions[session] = [
                {
                    "target_quantity": target_quantity,
                    "observation_date": row.date.date().isoformat(),
                    "released_at": row.release_ts.isoformat(),
                    "availability_assumed": bool(row.availability_assumed),
                    "reason": f"{settings.get('signal_transform', 'change')} {score:g} compared with threshold {row_threshold:g}",
                }
            ]
    elif strategy == "buy_and_hold":
        actions[0] = [
            {
                "target_quantity": quantity,
                "observation_date": None,
                "released_at": None,
                "availability_assumed": False,
                "reason": "Buy and hold at first available market open",
            }
        ]
    elif strategy == "moving_average":
        closes = all_bars["close"]
        all_indices = {day: index for index, day in enumerate(all_bars["date"])}
        for i, current in bars.iterrows():
            source_index = all_indices[current["date"]]
            if source_index < window - 1 or i + 1 >= len(bars):
                continue
            mean = float(closes.iloc[source_index - window + 1 : source_index + 1].mean())
            target_quantity = quantity if float(closes.iloc[source_index]) > mean else 0
            actions.setdefault(i + 1, []).append(
                {
                    "target_quantity": target_quantity,
                    "observation_date": str(current["date"]),
                    "released_at": current["close_time"].isoformat(),
                    "availability_assumed": False,
                    "reason": f"Close {closes.iloc[source_index]:g} vs {window}-session average {mean:g}",
                }
            )
    elif strategy == "custom":
        if custom_strategy is None:
            raise ValueError("A local custom strategy file is required for strategy='custom'.")
    else:
        raise ValueError(f"Unsupported strategy: {strategy}")

    cash, position = initial, 0.0
    trades: list[dict[str, Any]] = []
    equity_rows: list[dict[str, Any]] = []
    benchmark_cash, benchmark_position = initial, 0.0
    benchmark_trades: list[dict[str, Any]] = []
    for i, bar in bars.iterrows():
        for action in actions.get(i, []):
            delta = action["target_quantity"] - position
            if delta:
                fill_price = float(bar["open"]) * (1 + (slippage_bps / 10000 if delta > 0 else -slippage_bps / 10000))
                fees = abs(delta * fill_price) * fee_bps / 10000
                slip_cost = abs(delta) * abs(fill_price - float(bar["open"]))
                if delta > 0 and delta * fill_price + fees > cash:
                    raise ValueError(
                        f"Order on {bar['date']} needs {delta * fill_price + fees:.2f} cash but only {cash:.2f} is available."
                    )
                cash -= delta * fill_price + fees
                position += delta
                trades.append(
                    {
                        "trade_id": f"trade-{len(trades) + 1:04d}",
                        "side": "buy" if delta > 0 else "sell",
                        "symbol": settings.get("symbol", "TARGET"),
                        "quantity": abs(delta),
                        "signed_quantity": delta,
                        "decision_time": action["released_at"],
                        "fill_time": bar["open_time"].isoformat(),
                        "fill_date": str(bar["date"]),
                        "fill_price": fill_price,
                        "reference_open": float(bar["open"]),
                        "fees": fees,
                        "slippage_cost": slip_cost,
                        "signal_observation_date": action["observation_date"],
                        "signal_release_timestamp": action["released_at"],
                        "availability_assumed": action["availability_assumed"],
                        "trigger": action["reason"],
                    }
                )
        if i == 0:
            delta = 1.0
            fill = float(bar["open"]) * (1 + slippage_bps / 10000)
            fees = abs(delta * fill) * fee_bps / 10000
            if fill + fees > benchmark_cash:
                raise ValueError("The benchmark's one-unit buy exceeds available initial cash.")
            benchmark_cash -= fill + fees
            benchmark_position += delta
            benchmark_trades.append(
                {
                    "trade_id": "benchmark-entry",
                    "quantity": 1,
                    "fill_price": fill,
                    "fees": fees,
                    "slippage_cost": abs(fill - float(bar["open"])),
                }
            )
        equity_rows.append(
            {
                "date": str(bar["date"]),
                "equity": cash + position * float(bar["close"]),
                "benchmark_equity": benchmark_cash + benchmark_position * float(bar["close"]),
                "position": position,
                "close": float(bar["close"]),
            }
        )
        if strategy == "custom" and i + 1 < len(bars):
            decision_time = bar["close_time"]
            visible_signal = releases.loc[releases["release_ts"] <= decision_time].copy()
            context = StrategyContext(
                decision_time=decision_time,
                histories={
                    settings.get("symbol", "TARGET"): bars.iloc[: i + 1][["date", "open", "close"]].copy(),
                    "signal": visible_signal[["date", "value", "release_ts"]].copy(),
                },
                portfolio=PortfolioState(
                    cash=float(cash),
                    positions={settings.get("symbol", "TARGET"): float(position)},
                    equity=float(equity_rows[-1]["equity"]),
                ),
            )
            for order in custom_strategy.on_bar(context):
                if order.symbol != settings.get("symbol", "TARGET"):
                    raise ValueError(f"Custom order symbol {order.symbol!r} is not the selected target.")
                actions.setdefault(i + 1, []).append(
                    {
                        "target_quantity": float(order.target_quantity),
                        "observation_date": None,
                        "released_at": decision_time.isoformat(),
                        "availability_assumed": False,
                        "reason": order.reason or "Custom strategy target",
                    }
                )
    equity = pd.Series([row["equity"] for row in equity_rows])
    benchmark_equity = pd.Series([row["benchmark_equity"] for row in equity_rows])
    metrics = _metrics(equity, trades, initial, risk_free)
    benchmark_metrics = _metrics(benchmark_equity, benchmark_trades, initial, risk_free)
    last_equity_date = equity_rows[-1]["date"]
    in_sample_end = settings.get("in_sample_end")
    out_sample_start = settings.get("out_sample_start")
    if in_sample_end and out_sample_start and str(in_sample_end) >= str(out_sample_start):
        raise ValueError("The out-of-sample period must start after the in-sample period.")
    period_metrics: dict[str, Any] = {}
    if in_sample_end or out_sample_start:
        def period_result(key: str, begin: str | None, end: str | None, source_trades: list[dict[str, Any]]) -> dict[str, Any] | None:
            indices = [
                i for i, row in enumerate(equity_rows)
                if (not begin or row["date"] >= begin) and (not end or row["date"] <= end)
            ]
            if not indices:
                return None
            first, last = indices[0], indices[-1]
            base = initial if first == 0 else equity_rows[first - 1][key]
            series = pd.Series([base] + [equity_rows[i][key] for i in indices])
            segment_trades = [trade for trade in source_trades if equity_rows[first]["date"] <= trade.get("fill_date", equity_rows[first]["date"]) <= equity_rows[last]["date"]]
            return _metrics(series, segment_trades, base, risk_free)

        period_metrics = {
            "in_sample": period_result("equity", None, str(in_sample_end) if in_sample_end else None, trades),
            "out_of_sample": period_result("equity", str(out_sample_start) if out_sample_start else None, None, trades),
            "benchmark_in_sample": period_result("benchmark_equity", None, str(in_sample_end) if in_sample_end else None, benchmark_trades),
            "benchmark_out_of_sample": period_result("benchmark_equity", str(out_sample_start) if out_sample_start else None, None, benchmark_trades),
        }
    return {
        "strategy": strategy,
        "settings": settings,
        "metrics": metrics,
        "benchmark_metrics": benchmark_metrics,
        "period_metrics": period_metrics,
        "fitted_threshold": threshold,
        "threshold_mode": threshold_mode,
        "walk_forward": bool(settings.get("walk_forward", False)),
        "backtest_start_date": equity_rows[0]["date"],
        "backtest_start_reason": backtest_start_reason,
        "equity_curve": equity_rows,
        "trades": trades,
        "benchmark_trades": benchmark_trades,
        "assumptions": {
            "execution": "First session open strictly after publication/decision timestamp.",
            "price_data": "Daily bars; proxy open used if the imported series has no open column.",
            "fees": "Fee basis points applied to traded notional on every fill.",
            "slippage": "Basis-point adverse adjustment to the open on every fill.",
            "availability": "Rows without release timestamps are assumed available at observation-date end.",
            "shorting": allow_short,
            "cash_interest": "None.",
            "benchmark": "One unit bought at the first bar open with the same fee/slippage settings.",
            "last_bar": f"Positions are marked to the {last_equity_date} close; not force-liquidated.",
            "asset_and_orders": "One daily-bar price series, market orders, long/flat by default; optional shorting.",
        },
    }
