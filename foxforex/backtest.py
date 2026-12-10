"""Event-driven portfolio backtester.

Realism rules (each one exists because ignoring it inflates results):
  * Signals are computed on the close of bar t and executed at the OPEN of
    bar t+1 - never at the close that produced them.
  * Every market fill pays half the spread (hour-dependent, wide at the
    rollover) plus slippage. Prices in the data are treated as mid.
  * Stops are checked against the bar's high/low; a gap through the stop is
    filled at the (worse) open. If stop and target are both touched in the
    same bar, the STOP is assumed to have been hit first.
  * Financing is charged on every open position at each 22:00 UTC rollover
    (triple on Wednesday) at a flat pessimistic rate - never credited.
  * P&L is converted to the USD account currency at the prevailing rate.
  * Position sizes are integers that respect broker minimums and margin.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import instruments as instr
from . import rates as rates_mod
from .risk import OpenRisk, RiskConfig, RiskManager
from .strategies import Strategy

BAR_LEN = {"H1": pd.Timedelta("1h"), "H4": pd.Timedelta("4h"), "D1": pd.Timedelta("24h")}


@dataclass
class Position:
    symbol: str
    direction: int
    units: int
    entry_time: pd.Timestamp
    entry_price: float
    stop: float
    tp: float
    max_bars: int
    risk_frac: float
    risk_usd: float
    best: float
    bars: int = 0
    financing_usd: float = 0.0
    cost_usd: float = 0.0


@dataclass
class Result:
    equity: pd.Series
    trades: pd.DataFrame
    events: list = field(default_factory=list)
    refused: dict = field(default_factory=dict)
    initial_equity: float = 0.0


def _rollovers(t0: pd.Timestamp, length: pd.Timedelta) -> int:
    """Number of daily-rollover charges (22:00 UTC, Mon-Fri, Wed counts 3)
    that fall in (t0, t0 + length]."""
    t1 = t0 + length
    n = 0
    d = t0.normalize()
    while d <= t1:
        r = d + pd.Timedelta(hours=22)
        if t0 < r <= t1 and r.dayofweek < 5:
            n += 3 if r.dayofweek == 2 else 1
        d += pd.Timedelta(days=1)
    return n


def run(
    data: dict[str, pd.DataFrame],
    strategy: Strategy | dict[str, Strategy],
    risk: RiskConfig | None = None,
    initial_equity: float = 50.0,
    start: str | pd.Timestamp | None = None,
    end: str | pd.Timestamp | None = None,
    fx_rates: dict[str, pd.DataFrame] | None = None,
    spread_mult: float = 1.0,
    max_spread_mult: float = 3.0,
    financing: str = "rates",
    financing_markup: float = rates_mod.DEFAULT_MARKUP,
    financing_rate: float = instr.FINANCING_RATE_ANNUAL,
) -> Result:
    """Backtest one strategy (or one per symbol) on a basket of instruments.

    `data` holds bars of the strategy timeframe. Signals are computed on the
    whole history (indicators are causal), trading happens in [start, end).
    `fx_rates` supplies extra series for USD conversion of crosses.
    financing="rates": policy-rate differential minus `financing_markup`
    (credit or charge); financing="flat": always charge `financing_rate`.
    """
    risk = risk or RiskConfig()
    strats = strategy if isinstance(strategy, dict) else {s: strategy for s in data}
    rm = RiskManager(risk, initial_equity)
    start = pd.Timestamp(start, tz="UTC") if isinstance(start, str) else start
    end = pd.Timestamp(end, tz="UTC") if isinstance(end, str) else end

    # ---- precompute arrays per symbol
    S = {}
    for sym, df in data.items():
        st = strats[sym]
        sig = st.signals(df)
        idx = df.index
        mask = np.ones(len(df), bool)
        if start is not None:
            mask &= idx >= start
        if end is not None:
            mask &= idx < end
        S[sym] = dict(
            inst=instr.get(sym),
            t=idx,
            o=df["open"].to_numpy(float), h=df["high"].to_numpy(float),
            l=df["low"].to_numpy(float), c=df["close"].to_numpy(float),
            entry=sig["entry"].to_numpy(int),
            xl=sig["exit_long"].to_numpy(bool), xs=sig["exit_short"].to_numpy(bool),
            sd=sig["stop_dist"].to_numpy(float), td=sig["trail_dist"].to_numpy(float),
            tp=sig["tp_dist"].to_numpy(float), mb=sig["max_bars"].to_numpy(int),
            mask=mask, barlen=BAR_LEN[st.timeframe],
            oh=(df["open_hour"].to_numpy(int) if "open_hour" in df else idx.hour.to_numpy()),
        )

    # conversion series (closes) for crosses
    conv: dict[str, pd.Series] = {}
    for sym, d in S.items():
        cs = instr.conversion_symbol(d["inst"])
        if cs:
            src = (fx_rates or {}).get(cs, data.get(cs))
            if src is None:
                raise ValueError(f"{sym} needs {cs} prices for USD conversion")
            conv[cs] = src["close"]
    fx_last: dict[str, float] = {}

    # merged timeline
    all_t = sorted(set().union(*[set(d["t"][d["mask"]]) for d in S.values()]))
    ptr = {sym: 0 for sym in S}
    for sym, d in S.items():
        # position pointer at first index >= first timeline time
        ptr[sym] = int(np.searchsorted(d["t"].values, np.datetime64(all_t[0].to_datetime64()))) if all_t else 0
    conv_ptr = {k: 0 for k in conv}
    conv_arr = {k: (v.index.values, v.to_numpy(float)) for k, v in conv.items()}

    cash = initial_equity
    positions: dict[str, Position] = {}
    pending: dict[str, dict] = {}
    last_close: dict[str, float] = {}
    trades = []
    eq_t, eq_v = [], []
    refused: dict[str, int] = {}

    def q2usd(inst, price):
        return instr.quote_to_usd(inst, price, fx_last)

    def close_pos(pos: Position, t, fill: float, reason: str, mid_ref: float):
        nonlocal cash
        inst = S[pos.symbol]["inst"]
        qu = q2usd(inst, fill)
        pnl = pos.direction * (fill - pos.entry_price) * pos.units * qu
        cost = abs(fill - mid_ref) * pos.units * qu
        cash += pnl - pos.financing_usd
        trades.append(dict(
            symbol=pos.symbol, direction=pos.direction, units=pos.units,
            entry_time=pos.entry_time, exit_time=t, entry_price=pos.entry_price, exit_price=fill,
            pnl_usd=pnl - pos.financing_usd, financing_usd=pos.financing_usd,
            cost_usd=pos.cost_usd + cost, risk_usd=pos.risk_usd,
            r_multiple=(pnl - pos.financing_usd) / pos.risk_usd if pos.risk_usd > 0 else np.nan,
            bars=pos.bars, reason=reason,
        ))
        del positions[pos.symbol]

    def equity_now() -> float:
        e = cash
        for p in positions.values():
            inst = S[p.symbol]["inst"]
            px = last_close[p.symbol]
            e += p.direction * (px - p.entry_price) * p.units * q2usd(inst, px) - p.financing_usd
        return e

    for t in all_t:
        tv = np.datetime64(t.to_datetime64())
        for k, (ti, vi) in conv_arr.items():
            j = conv_ptr[k]
            while j < len(ti) and ti[j] < tv:  # closes of bars that started before t (no look-ahead)
                j += 1
            conv_ptr[k] = j
            if j > 0:
                fx_last[k] = vi[j - 1]
        for sym, d in S.items():
            i = ptr[sym]
            if i >= len(d["t"]) or d["t"][i] != t:
                continue
            ptr[sym] = i + 1
            if not d["mask"][i]:
                continue
            inst = d["inst"]
            o, h, l, c = d["o"][i], d["h"][i], d["l"][i], d["c"][i]
            fx_last[sym] = o  # best known price at the open
            # Opening fills: priced at the hour the bar really opens. The live
            # agent refuses to enter while the spread is > max_spread_mult x
            # normal and retries hourly, so a fill in the rollover is priced
            # at the next tolerable hour's spread (1.8x) instead.
            m_open = instr.spread_multiplier(int(d["oh"][i]))
            if m_open > max_spread_mult:
                m_open = 1.8
            hs = 0.5 * inst.spread * spread_mult * m_open
            slip = inst.slippage

            # (a) pending orders at the open
            pd_ = pending.pop(sym, None)
            if pd_ is not None:
                pos = positions.get(sym)
                if pos is not None and pd_.get("exit"):
                    fill = o - hs - slip if pos.direction > 0 else o + hs + slip
                    close_pos(pos, t, fill, pd_["exit"], o)
                if pd_.get("enter") and sym not in positions:
                    dirn = pd_["enter"]
                    fill = o + hs + slip if dirn > 0 else o - hs - slip
                    eq = equity_now() if last_close else cash
                    open_r = [
                        OpenRisk(p.symbol, S[p.symbol]["inst"].base, S[p.symbol]["inst"].quote, p.direction,
                                 p.risk_frac, p.units * last_close[p.symbol] * q2usd(S[p.symbol]["inst"], last_close[p.symbol]),
                                 S[p.symbol]["inst"].margin_rate)
                        for p in positions.values()
                    ]
                    qu = q2usd(inst, fill)
                    # risk is measured from the actual fill to the stop, incl. the exit spread
                    stop_dist = pd_["stop_dist"]
                    units, why = rm.size(
                        equity=eq, symbol=sym, base=inst.base, quote=inst.quote, direction=dirn,
                        price=fill, stop_dist=stop_dist + hs + slip, quote_usd=qu,
                        margin_rate=inst.margin_rate, open_positions=open_r,
                    )
                    if units > 0:
                        stop = fill - dirn * stop_dist
                        tp = fill + dirn * pd_["tp_dist"] if np.isfinite(pd_["tp_dist"]) else np.nan
                        risk_usd = (stop_dist + hs + slip) * units * qu
                        positions[sym] = Position(
                            sym, dirn, units, t, fill, stop, tp, pd_["max_bars"],
                            risk_usd / eq, risk_usd, best=o,
                            cost_usd=abs(fill - o) * units * qu,
                        )
                    else:
                        refused[why.split(" (")[0]] = refused.get(why.split(" (")[0], 0) + 1

            # (b) intrabar stop / target
            pos = positions.get(sym)
            if pos is not None:
                if pos.direction > 0:
                    stop_hit = l - hs <= pos.stop
                    tp_hit = np.isfinite(pos.tp) and h - hs >= pos.tp
                    if stop_hit:
                        fill = min(o - hs, pos.stop) - slip
                        close_pos(pos, t, fill, "stop", min(o, pos.stop + hs))
                    elif tp_hit:
                        close_pos(pos, t, max(o - hs, pos.tp), "target", pos.tp + hs)
                else:
                    stop_hit = h + hs >= pos.stop
                    tp_hit = np.isfinite(pos.tp) and l + hs <= pos.tp
                    if stop_hit:
                        fill = max(o + hs, pos.stop) + slip
                        close_pos(pos, t, fill, "stop", max(o, pos.stop - hs))
                    elif tp_hit:
                        close_pos(pos, t, min(o + hs, pos.tp), "target", pos.tp - hs)

            # (c) bar close bookkeeping
            last_close[sym] = c
            fx_last[sym] = c
            pos = positions.get(sym)
            if pos is not None:
                pos.bars += 1
                nroll = _rollovers(t, d["barlen"])
                if nroll:
                    notional = pos.units * c * q2usd(inst, c)
                    if financing == "flat":
                        ann = -financing_rate
                    else:
                        ann = rates_mod.daily_financing_rate(inst.base, inst.quote, pos.direction, t.date(), financing_markup)
                    pos.financing_usd -= notional * ann / 365.0 * nroll
                td = d["td"][i]
                if pos.direction > 0:
                    pos.best = max(pos.best, c)
                    if np.isfinite(td):
                        pos.stop = max(pos.stop, pos.best - td)
                else:
                    pos.best = min(pos.best, c)
                    if np.isfinite(td):
                        pos.stop = min(pos.stop, pos.best + td)

            # (d) new signals -> orders for the next open
            e = d["entry"][i]
            order = {}
            if pos is not None:
                if pos.direction > 0 and (d["xl"][i] or e < 0):
                    order["exit"] = "signal"
                elif pos.direction < 0 and (d["xs"][i] or e > 0):
                    order["exit"] = "signal"
                elif pos.max_bars and pos.bars >= pos.max_bars:
                    order["exit"] = "time"
            if e != 0 and (pos is None or ("exit" in order and pos.direction != e)):
                sd = d["sd"][i]
                if np.isfinite(sd) and sd > 0:
                    order.update(enter=int(e), stop_dist=float(sd), tp_dist=float(d["tp"][i]), max_bars=int(d["mb"][i]))
            if order:
                pending[sym] = order

        eq = equity_now()
        rm.on_equity(t, eq)
        eq_t.append(t)
        eq_v.append(eq)

    # close everything at the end at the last close (mark-to-market, with costs)
    for sym, pos in list(positions.items()):
        d = S[sym]
        inst = d["inst"]
        hs = 0.5 * inst.spread * spread_mult
        c = last_close[sym]
        fill = c - hs if pos.direction > 0 else c + hs
        close_pos(pos, eq_t[-1], fill, "end", c)
    if eq_v:
        eq_v[-1] = cash
    tr = pd.DataFrame(trades)
    return Result(pd.Series(eq_v, index=pd.DatetimeIndex(eq_t), name="equity"), tr, rm.state.events, refused, initial_equity)
