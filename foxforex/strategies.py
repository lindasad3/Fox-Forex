"""Strategy library.

A strategy is a pure function of past bars. `signals(df)` returns, for every
bar t (decided on the CLOSE of t, executed at the OPEN of t+1):

    entry      +1 open/keep long, -1 open/keep short, 0 nothing new
    exit_long  True -> close an open long at next open
    exit_short True -> close an open short at next open
    stop_dist  initial protective stop distance (price units, > 0)
    trail_dist trailing-stop distance from the best close since entry (NaN = none)
    tp_dist    take-profit distance (NaN = none)
    max_bars   time stop in bars (0 = none)

The same object is used by the backtester and by the live agent, so research
results and live behaviour cannot drift apart.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from . import indicators as ind

COLUMNS = ["entry", "exit_long", "exit_short", "stop_dist", "trail_dist", "tp_dist", "max_bars"]


def _frame(index) -> pd.DataFrame:
    out = pd.DataFrame(index=index)
    out["entry"] = 0
    out["exit_long"] = False
    out["exit_short"] = False
    out["stop_dist"] = np.nan
    out["trail_dist"] = np.nan
    out["tp_dist"] = np.nan
    out["max_bars"] = 0
    return out


@dataclass
class Strategy:
    timeframe: str = "D1"

    @property
    def name(self) -> str:
        p = {k: v for k, v in asdict(self).items() if k != "timeframe"}
        return f"{type(self).__name__}[{self.timeframe}]" + "(" + ",".join(f"{k}={v}" for k, v in p.items()) + ")"

    def warmup(self) -> int:
        return 300

    def signals(self, df: pd.DataFrame) -> pd.DataFrame:  # pragma: no cover - interface
        raise NotImplementedError


@dataclass
class DonchianTrend(Strategy):
    """Classic breakout trend-following (Turtle family): enter on an N-bar
    high/low close breakout, exit on an M-bar opposite breakout or an ATR
    trailing stop. Long-only history of positive expectancy in FX futures,
    driven by a small number of large trends (low win rate, high payoff)."""
    entry_n: int = 55
    exit_n: int = 20
    atr_n: int = 20
    stop_atr: float = 2.0
    trail_atr: float = 3.0

    def warmup(self) -> int:
        return max(self.entry_n, self.exit_n, self.atr_n) + 5

    def signals(self, df):
        out = _frame(df.index)
        a = ind.atr(df, self.atr_n)
        hi, lo = ind.donchian_high(df, self.entry_n), ind.donchian_low(df, self.entry_n)
        xhi, xlo = ind.donchian_high(df, self.exit_n), ind.donchian_low(df, self.exit_n)
        c = df["close"]
        out.loc[c > hi, "entry"] = 1
        out.loc[c < lo, "entry"] = -1
        out["exit_long"] = c < xlo
        out["exit_short"] = c > xhi
        out["stop_dist"] = self.stop_atr * a
        out["trail_dist"] = self.trail_atr * a if self.trail_atr > 0 else np.nan
        out.loc[a.isna(), "entry"] = 0
        return out


@dataclass
class EmaTrend(Strategy):
    """Moving-average regime: long while fast EMA > slow EMA, short below.
    Entry only on a regime change (no re-entry mid-trend after a stop)."""
    fast: int = 20
    slow: int = 100
    atr_n: int = 20
    stop_atr: float = 3.0
    trail_atr: float = 4.0

    def warmup(self) -> int:
        return self.slow * 3

    def signals(self, df):
        out = _frame(df.index)
        a = ind.atr(df, self.atr_n)
        f, s = ind.ema(df["close"], self.fast), ind.ema(df["close"], self.slow)
        regime = np.sign(f - s).fillna(0)
        flip = regime != regime.shift(1)
        out.loc[flip & (regime > 0), "entry"] = 1
        out.loc[flip & (regime < 0), "entry"] = -1
        out["exit_long"] = regime < 0
        out["exit_short"] = regime > 0
        out["stop_dist"] = self.stop_atr * a
        out["trail_dist"] = self.trail_atr * a if self.trail_atr > 0 else np.nan
        out.loc[a.isna() | s.isna(), "entry"] = 0
        return out


@dataclass
class TSMomentum(Strategy):
    """Time-series momentum (Moskowitz, Ooi & Pedersen 2012): position = sign
    of the trailing `lookback`-bar return; entry when the sign changes; a wide
    ATR stop protects against regime breaks."""
    lookback: int = 120
    atr_n: int = 20
    stop_atr: float = 4.0
    trail_atr: float = 0.0

    def warmup(self) -> int:
        return self.lookback + self.atr_n + 5

    def signals(self, df):
        out = _frame(df.index)
        a = ind.atr(df, self.atr_n)
        mom = np.sign(df["close"] / df["close"].shift(self.lookback) - 1).fillna(0)
        flip = mom != mom.shift(1)
        out.loc[flip & (mom > 0), "entry"] = 1
        out.loc[flip & (mom < 0), "entry"] = -1
        out["exit_long"] = mom < 0
        out["exit_short"] = mom > 0
        out["stop_dist"] = self.stop_atr * a
        out["trail_dist"] = self.trail_atr * a if self.trail_atr > 0 else np.nan
        out.loc[a.isna(), "entry"] = 0
        return out


@dataclass
class MeanReversion(Strategy):
    """Fade statistically stretched moves when the market is NOT trending
    (ADX filter). Exit at the mean, on the stop, or after max_bars."""
    n: int = 20
    z_entry: float = 2.0
    z_exit: float = 0.0
    adx_n: int = 14
    adx_max: float = 20.0
    atr_n: int = 14
    stop_atr: float = 2.0
    max_hold: int = 10

    def warmup(self) -> int:
        return max(self.n, self.adx_n * 3, self.atr_n) + 5

    def signals(self, df):
        out = _frame(df.index)
        z = ind.zscore(df["close"], self.n)
        ax = ind.adx(df, self.adx_n)
        a = ind.atr(df, self.atr_n)
        calm = ax < self.adx_max
        out.loc[(z < -self.z_entry) & calm, "entry"] = 1
        out.loc[(z > self.z_entry) & calm, "entry"] = -1
        out["exit_long"] = z > -self.z_exit
        out["exit_short"] = z < self.z_exit
        out["stop_dist"] = self.stop_atr * a
        out["max_bars"] = self.max_hold
        out.loc[a.isna() | z.isna() | ax.isna(), "entry"] = 0
        return out


@dataclass
class SessionBreakout(Strategy):
    """Intraday (H1): breakout of the Asian range (00:00-07:00 UTC) during
    the London morning; stop at the opposite side of the range; target in R
    multiples; flat by `close_hour` UTC. One trade per day max."""
    timeframe: str = "H1"
    range_start: int = 0
    range_end: int = 7
    last_entry_hour: int = 11
    close_hour: int = 19
    tp_r: float = 1.5
    min_range_atr: float = 0.3
    max_range_atr: float = 1.5

    def warmup(self) -> int:
        return 24 * 25

    def signals(self, df):
        out = _frame(df.index)
        h = df.index.hour
        day = df.index.normalize()
        in_rng = (h >= self.range_start) & (h < self.range_end)
        rh = df["high"].where(in_rng).groupby(day).transform("max")
        rl = df["low"].where(in_rng).groupby(day).transform("min")
        # typical 24h range over the last ~20 days (causal)
        rng24 = df["high"].rolling(24, min_periods=20).max() - df["low"].rolling(24, min_periods=20).min()
        d_atr = rng24.rolling(24 * 20, min_periods=24 * 10).mean()
        width = rh - rl
        ok = (width > self.min_range_atr * d_atr) & (width < self.max_range_atr * d_atr)
        window = (h >= self.range_end) & (h < self.last_entry_hour)
        c = df["close"]
        up = window & ok & (c > rh)
        dn = window & ok & (c < rl)
        # first signal of the day only
        first_up = up & (up.groupby(day).cumsum() == 1)
        first_dn = dn & (dn.groupby(day).cumsum() == 1)
        any_before = (up | dn).groupby(day).cumsum()
        out.loc[first_up & (any_before == 1), "entry"] = 1
        out.loc[first_dn & (any_before == 1), "entry"] = -1
        # stop at the other side of the range (from the signal close)
        out["stop_dist"] = np.where(out["entry"] > 0, c - rl, np.where(out["entry"] < 0, rh - c, width))
        out["tp_dist"] = self.tp_r * out["stop_dist"]
        flat = h >= self.close_hour - 1
        out["exit_long"] = flat
        out["exit_short"] = flat
        out.loc[out["stop_dist"] <= 0, "entry"] = 0
        return out


@dataclass
class Ensemble(Strategy):
    """Trend ensemble: votes of several trend models at different horizons.
    Enters when at least `min_votes` agree; exits when the vote turns."""
    lookbacks: tuple = (20, 60, 120, 250)
    min_votes: int = 3
    atr_n: int = 20
    stop_atr: float = 3.0
    trail_atr: float = 4.0

    def warmup(self) -> int:
        return max(self.lookbacks) + self.atr_n + 5

    def signals(self, df):
        out = _frame(df.index)
        a = ind.atr(df, self.atr_n)
        c = df["close"]
        votes = sum(np.sign(c / c.shift(n) - 1).fillna(0) for n in self.lookbacks)
        k = len(self.lookbacks)
        thr = 2 * self.min_votes - k  # votes sum needed for min_votes agreeing
        state = pd.Series(np.where(votes >= thr, 1, np.where(votes <= -thr, -1, 0)), index=df.index)
        flip = state != state.shift(1)
        out.loc[flip & (state > 0), "entry"] = 1
        out.loc[flip & (state < 0), "entry"] = -1
        out["exit_long"] = votes <= 0
        out["exit_short"] = votes >= 0
        out["stop_dist"] = self.stop_atr * a
        out["trail_dist"] = self.trail_atr * a if self.trail_atr > 0 else np.nan
        out.loc[a.isna(), "entry"] = 0
        return out


REGISTRY = {
    "DonchianTrend": DonchianTrend,
    "EmaTrend": EmaTrend,
    "TSMomentum": TSMomentum,
    "MeanReversion": MeanReversion,
    "SessionBreakout": SessionBreakout,
    "Ensemble": Ensemble,
}


def build(kind: str, **params) -> Strategy:
    if "lookbacks" in params:
        params["lookbacks"] = tuple(params["lookbacks"])
    return REGISTRY[kind](**params)
