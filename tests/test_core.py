import numpy as np
import pandas as pd
import pytest

from foxforex import backtest, indicators as ind, rates, strategies as S
from foxforex.risk import OpenRisk, RiskConfig, RiskManager


def synthetic(n=800, seed=1, start="2015-01-05", freq="24h", drift=0.0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    r = rng.normal(drift, 0.006, n)
    c = 1.2 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.002, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.002, n)))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": 1.0}, index=idx)


@pytest.mark.parametrize("fn", [
    lambda d: ind.atr(d, 14), lambda d: ind.ema(d.close, 20), lambda d: ind.rsi(d.close, 14),
    lambda d: ind.adx(d, 14), lambda d: ind.donchian_high(d, 20), lambda d: ind.zscore(d.close, 20),
    lambda d: ind.efficiency_ratio(d.close, 20),
])
def test_indicators_are_causal(fn):
    d = synthetic()
    full = fn(d)
    for cut in (300, 450, 799):
        part = fn(d.iloc[: cut + 1])
        assert np.allclose(full.iloc[: cut + 1].fillna(-1), part.fillna(-1))


@pytest.mark.parametrize("st", [S.DonchianTrend(), S.EmaTrend(fast=10, slow=50), S.TSMomentum(lookback=60),
                                S.MeanReversion(), S.Ensemble(lookbacks=(20, 60, 120))])
def test_strategy_signals_are_causal(st):
    d = synthetic()
    full = st.signals(d)
    for cut in (400, 650):
        part = st.signals(d.iloc[: cut + 1])
        pd.testing.assert_frame_equal(full.iloc[: cut + 1], part, check_dtype=False)


def test_session_breakout_causal():
    d = synthetic(n=24 * 60, freq="1h")
    st = S.SessionBreakout()
    full = st.signals(d)
    cut = 24 * 45 + 9  # mid-morning: range known, day not finished
    part = st.signals(d.iloc[: cut + 1])
    pd.testing.assert_frame_equal(full.iloc[: cut + 1], part, check_dtype=False)


def test_risk_sizing_basic():
    rm = RiskManager(RiskConfig(risk_per_trade=0.01), 50.0)
    units, why = rm.size(equity=50, symbol="EURUSD", base="EUR", quote="USD", direction=1, price=1.1,
                         stop_dist=0.01, quote_usd=1.0, margin_rate=1 / 30, open_positions=[])
    assert why == "ok" and units == 50  # 0.50 USD / 0.01 USD per unit


def test_risk_refuses_when_broker_minimum_too_big():
    rm = RiskManager(RiskConfig(risk_per_trade=0.01, min_units=1000, unit_step=1000), 50.0)
    units, why = rm.size(equity=50, symbol="EURUSD", base="EUR", quote="USD", direction=1, price=1.1,
                         stop_dist=0.01, quote_usd=1.0, margin_rate=1 / 30, open_positions=[])
    assert units == 0 and "minimum" in why


def test_risk_currency_concentration():
    rm = RiskManager(RiskConfig(risk_per_trade=0.01, max_currency_risk=0.015), 50.0)
    open_ = [OpenRisk("EURUSD", "EUR", "USD", 1, 0.01, 50, 1 / 30)]  # short USD 1%
    units, why = rm.size(equity=50, symbol="GBPUSD", base="GBP", quote="USD", direction=1, price=1.3,
                         stop_dist=0.01, quote_usd=1.0, margin_rate=1 / 30, open_positions=open_)
    # only 0.5 % of USD room left -> half size
    assert units == 25
    units2, why2 = rm.size(equity=50, symbol="GBPUSD", base="GBP", quote="USD", direction=-1, price=1.3,
                           stop_dist=0.01, quote_usd=1.0, margin_rate=1 / 30, open_positions=open_)
    assert units2 == 50  # opposite direction offsets USD exposure


def test_kill_switch_and_drawdown_scaling():
    rm = RiskManager(RiskConfig(dd_reduce_start=0.1, dd_halt=0.25), 100.0)
    rm.on_equity(pd.Timestamp("2020-01-01", tz="UTC"), 100)
    assert rm.risk_multiplier(95) == 1.0
    assert 0 < rm.risk_multiplier(80) < 1
    rm.on_equity(pd.Timestamp("2020-01-02", tz="UTC"), 74)
    assert rm.state.halted
    units, why = rm.size(equity=74, symbol="EURUSD", base="EUR", quote="USD", direction=1, price=1.1,
                         stop_dist=0.01, quote_usd=1.0, margin_rate=1 / 30, open_positions=[])
    assert units == 0 and why.startswith("halted")


def test_rollover_counting():
    mon = pd.Timestamp("2024-01-08 20:00", tz="UTC")  # Monday
    assert backtest._rollovers(mon, pd.Timedelta("24h")) == 1
    wed = pd.Timestamp("2024-01-10 20:00", tz="UTC")
    assert backtest._rollovers(wed, pd.Timedelta("24h")) == 3
    sat = pd.Timestamp("2024-01-13 20:00", tz="UTC")
    assert backtest._rollovers(sat, pd.Timedelta("24h")) == 0
    assert backtest._rollovers(pd.Timestamp("2024-01-08 12:00", tz="UTC"), pd.Timedelta("4h")) == 0


def test_financing_sign():
    d = pd.Timestamp("2023-06-01").date()
    # 2023: USD ~5.1 %, JPY ~-0.1 %: long USDJPY earns carry minus mark-up
    assert rates.daily_financing_rate("USD", "JPY", +1, d, 0.02) > 0
    assert rates.daily_financing_rate("USD", "JPY", -1, d, 0.02) < -0.05


def test_backtest_accounting_consistency():
    d = {"EURUSD": synthetic(drift=0.0005), "GBPUSD": synthetic(seed=3, drift=-0.0003)}
    st = S.EmaTrend(fast=10, slow=50, stop_atr=2.0, trail_atr=3.0)
    res = backtest.run(d, st, RiskConfig(), 1000.0, start="2015-06-01")
    assert len(res.trades) > 5
    # final equity == initial + realised trade P&L (everything closed at the end)
    assert res.equity.iloc[-1] == pytest.approx(1000.0 + res.trades.pnl_usd.sum(), rel=1e-9)
    assert (res.trades.cost_usd > 0).all()
    assert (res.trades.entry_time >= pd.Timestamp("2015-06-01", tz="UTC")).all()
    # no trade risks much more than the budget (stop gaps aside)
    assert (res.trades.r_multiple > -3).all()


def test_stop_is_respected_on_gap():
    idx = pd.date_range("2020-01-06", periods=6, freq="24h", tz="UTC")
    df = pd.DataFrame({"open": [1, 1, 1, 1, 0.9, 0.9], "high": [1.01] * 4 + [0.91, 0.91],
                       "low": [0.99] * 4 + [0.89, 0.89], "close": [1, 1, 1, 1, 0.9, 0.9], "volume": 1.0}, index=idx)

    class AlwaysLong(S.Strategy):
        def warmup(self):
            return 0

        def signals(self, d):
            out = S._frame(d.index)
            out["entry"] = 1
            out["stop_dist"] = 0.02
            return out

    res = backtest.run({"EURUSD": df}, AlwaysLong(), RiskConfig(), 1000.0)
    t = res.trades.iloc[0]
    assert t.reason == "stop"
    assert t.exit_price <= 0.9  # gapped through the 0.98 stop -> filled at the open, not at the stop
