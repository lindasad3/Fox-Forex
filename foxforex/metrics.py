"""Performance statistics, with the uncertainty attached."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats as sst


def daily_returns(equity: pd.Series) -> pd.Series:
    d = equity.resample("1D").last().dropna()
    return d.pct_change().dropna()


def max_drawdown(equity: pd.Series) -> float:
    peak = equity.cummax()
    return float((1 - equity / peak).max()) if len(equity) else 0.0


def summary(res, label: str = "") -> dict:
    eq = res.equity
    tr = res.trades
    out = {"label": label}
    if len(eq) < 2:
        return out | {"trades": 0}
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    final = float(eq.iloc[-1])
    r = daily_returns(eq)
    # FX trades ~260 days/yr; daily resample includes weekend NaNs dropped
    ann = 260
    vol = r.std() * math.sqrt(ann) if len(r) > 2 else np.nan
    sharpe = r.mean() / r.std() * math.sqrt(ann) if len(r) > 2 and r.std() > 0 else np.nan
    downside = r[r < 0].std() * math.sqrt(ann) if (r < 0).sum() > 2 else np.nan
    cagr = (final / res.initial_equity) ** (1 / years) - 1 if years > 0 and final > 0 else -1.0
    mdd = max_drawdown(eq)
    out.update(
        start=str(eq.index[0].date()), end=str(eq.index[-1].date()), years=round(years, 2),
        final_equity=round(final, 2), total_return=round(final / res.initial_equity - 1, 4),
        cagr=round(cagr, 4), vol=round(float(vol), 4) if vol == vol else None,
        sharpe=round(float(sharpe), 3) if sharpe == sharpe else None,
        sortino=round(float(r.mean() * ann / downside), 3) if downside and downside == downside else None,
        max_dd=round(mdd, 4), calmar=round(cagr / mdd, 3) if mdd > 0 else None,
        # t-stat of mean daily return (H0: zero edge)
        t_stat=round(float(r.mean() / (r.std() / math.sqrt(len(r)))), 2) if len(r) > 2 and r.std() > 0 else None,
    )
    if len(tr):
        wins = tr[tr.pnl_usd > 0]
        losses = tr[tr.pnl_usd <= 0]
        gp, gl = wins.pnl_usd.sum(), -losses.pnl_usd.sum()
        R = tr.r_multiple.replace([np.inf, -np.inf], np.nan).dropna()
        out.update(
            trades=int(len(tr)), trades_per_year=round(len(tr) / years, 1) if years else None,
            win_rate=round(len(wins) / len(tr), 3),
            profit_factor=round(gp / gl, 3) if gl > 0 else None,
            avg_R=round(float(R.mean()), 3) if len(R) else None,
            R_t_stat=round(float(R.mean() / (R.std() / math.sqrt(len(R)))), 2) if len(R) > 2 and R.std() > 0 else None,
            avg_bars=round(float(tr.bars.mean()), 1),
            costs_usd=round(float(tr.cost_usd.sum()), 2),
            financing_usd=round(float(tr.financing_usd.sum()), 2),
            gross_pnl_usd=round(float(tr.pnl_usd.sum() + tr.cost_usd.sum() + tr.financing_usd.sum()), 2),
        )
    else:
        out["trades"] = 0
    out["halted"] = bool(res.events)
    out["refused"] = dict(res.refused)
    return out


def yearly_returns(equity: pd.Series) -> pd.Series:
    y = equity.resample("YE").last()
    first = equity.iloc[0]
    return y.pct_change().fillna(y.iloc[0] / first - 1).round(4)


# ---------------------------------------------------------------- overfitting
def probabilistic_sharpe(sr: float, n: int, skew: float, kurt: float, sr_benchmark: float = 0.0) -> float:
    """Bailey & Lopez de Prado PSR. sr, sr_benchmark are per-period (not annualised)."""
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr ** 2))
    return float(sst.norm.cdf((sr - sr_benchmark) * math.sqrt(n - 1) / denom))


def deflated_sharpe(returns: pd.Series, n_trials: int, sr_trials_std: float) -> float:
    """Deflated Sharpe Ratio: probability that the true Sharpe is > 0 after
    accounting for having picked the best of `n_trials` configurations.
    `sr_trials_std` = std of the per-period Sharpe ratios across trials."""
    r = returns.dropna()
    n = len(r)
    if n < 10 or r.std() == 0:
        return float("nan")
    sr = r.mean() / r.std()
    emc = 0.5772156649
    n_trials = max(2, n_trials)
    sr0 = sr_trials_std * ((1 - emc) * sst.norm.ppf(1 - 1 / n_trials) + emc * sst.norm.ppf(1 - 1 / (n_trials * math.e)))
    return probabilistic_sharpe(sr, n, float(sst.skew(r)), float(sst.kurtosis(r, fisher=False)), sr0)


def bootstrap_trades(trades: pd.DataFrame, initial: float, risk_per_trade: float, n_paths: int = 2000,
                     horizon: int | None = None, seed: int = 7) -> dict:
    """Monte-Carlo on the sequence of trade R-multiples (fixed-fractional
    compounding). Answers: how bad can the drawdown get with the SAME edge
    and a different luck of the draw? And what is the chance of ruin?"""
    R = trades.r_multiple.replace([np.inf, -np.inf], np.nan).dropna().to_numpy()
    if len(R) < 10:
        return {}
    rng = np.random.default_rng(seed)
    h = horizon or len(R)
    samples = rng.choice(R, size=(n_paths, h), replace=True)
    growth = 1 + risk_per_trade * samples
    paths = initial * np.cumprod(growth, axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.full((n_paths, 1), initial), paths], axis=1), axis=1)[:, 1:]
    dd = (1 - paths / peak).max(axis=1)
    final = paths[:, -1]
    return {
        "n_trades_per_path": h,
        "median_final": round(float(np.median(final)), 2),
        "p05_final": round(float(np.percentile(final, 5)), 2),
        "p95_final": round(float(np.percentile(final, 95)), 2),
        "prob_loss": round(float((final < initial).mean()), 3),
        "median_max_dd": round(float(np.median(dd)), 3),
        "p95_max_dd": round(float(np.percentile(dd, 95)), 3),
        "prob_dd_over_25pct": round(float((dd > 0.25).mean()), 3),
        "prob_ruin_50pct": round(float((paths.min(axis=1) < 0.5 * initial).mean()), 4),
    }
