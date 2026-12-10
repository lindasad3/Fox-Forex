"""Paper broker: simulated execution with the same cost model as the
backtester. Two uses:
  * replay: drive the live agent through historical H1 data (parity test
    between the live code path and the research backtester);
  * paper trading on a candle feed, with state persisted to JSON.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .. import instruments as instr
from .. import rates as rates_mod
from ..data import resample
from .base import Account, Broker, BrokerTrade, Fill, OrderRejected

BAR = {"H1": pd.Timedelta("1h"), "H4": pd.Timedelta("4h"), "D1": pd.Timedelta("24h")}


class HistoricalFeed:
    """Serves only what was knowable at `now` (complete bars)."""

    def __init__(self, h1: dict[str, pd.DataFrame]):
        self.h1 = h1
        self._rs: dict = {}

    def bars(self, symbol: str, timeframe: str) -> pd.DataFrame:
        key = (symbol, timeframe)
        if key not in self._rs:
            self._rs[key] = resample(self.h1[symbol], timeframe)
        return self._rs[key]

    def candles(self, symbol: str, timeframe: str, count: int, now: pd.Timestamp) -> pd.DataFrame:
        b = self.bars(symbol, timeframe)
        done = b[b.index + BAR[timeframe] <= now]
        return done.iloc[-count:]

    def h1_between(self, symbol: str, t0: pd.Timestamp, t1: pd.Timestamp) -> pd.DataFrame:
        d = self.h1[symbol]
        return d[(d.index >= t0) & (d.index < t1)]

    def price(self, symbol: str, now: pd.Timestamp) -> tuple[float, int]:
        """Mid price available at `now` = open of the H1 bar starting at/after now."""
        d = self.h1[symbol]
        i = d.index.searchsorted(now)
        if i >= len(d):
            return float(d["close"].iloc[-1]), d.index[-1].hour
        return float(d["open"].iloc[i]), d.index[i].hour


class PaperBroker(Broker):
    name = "paper"

    def __init__(self, feed: HistoricalFeed, initial_balance: float = 50.0, state_path: str | Path | None = None,
                 financing_markup: float = rates_mod.DEFAULT_MARKUP):
        self.feed = feed
        self.now = None
        self.balance = initial_balance
        self.trades: dict[str, dict] = {}
        self.closed: list[dict] = []
        self.next_id = 1
        self.last_check: pd.Timestamp | None = None
        self.state_path = Path(state_path) if state_path else None
        self.markup = financing_markup
        if self.state_path and self.state_path.exists():
            self._load()

    # ------------------------------------------------------------ clock
    def advance(self, now: pd.Timestamp) -> None:
        """Move the clock; trigger stops and charge financing in between."""
        if self.last_check is not None:
            for tid, t in list(self.trades.items()):
                bars = self.feed.h1_between(t["symbol"], max(self.last_check, pd.Timestamp(t["open_time"])), now)
                inst = instr.get(t["symbol"])
                for ts, b in bars.iterrows():
                    if pd.Timestamp(t["open_time"]) > ts:
                        continue
                    hs = 0.5 * inst.spread * instr.spread_multiplier(ts.hour)
                    if t["units"] > 0 and b.low - hs <= t["stop"]:
                        self._close(tid, min(b.open - hs, t["stop"]) - inst.slippage, ts, "stop")
                        break
                    if t["units"] < 0 and b.high + hs >= t["stop"]:
                        self._close(tid, max(b.open + hs, t["stop"]) + inst.slippage, ts, "stop")
                        break
                    if ts.hour == 21 and ts.dayofweek < 5:  # rollover at 22:00
                        n = 3 if ts.dayofweek == 2 else 1
                        ann = rates_mod.daily_financing_rate(inst.base, inst.quote, np.sign(t["units"]), ts.date(), self.markup)
                        notional = abs(t["units"]) * b.close * self._q2usd(inst, b.close, ts)
                        t["financing"] = t.get("financing", 0.0) - notional * ann / 365 * n
        self.now = now
        self.last_check = now
        self._save()

    # ------------------------------------------------------------ helpers
    def _q2usd(self, inst, price, ts):
        fx = {}
        cs = instr.conversion_symbol(inst)
        if cs:
            fx[cs], _ = self.feed.price(cs, ts)
        return instr.quote_to_usd(inst, price, fx)

    def _mid(self, symbol):
        return self.feed.price(symbol, self.now)

    def _close(self, tid, price, ts, reason):
        t = self.trades.pop(tid)
        inst = instr.get(t["symbol"])
        pnl = (price - t["entry_price"]) * t["units"] * self._q2usd(inst, price, ts) - t.get("financing", 0.0)
        self.balance += pnl
        self.closed.append(t | {"exit_price": price, "exit_time": str(ts), "pnl_usd": pnl, "reason": reason})
        return price

    # ------------------------------------------------------------ Broker API
    def account(self) -> Account:
        upl = 0.0
        margin = 0.0
        for t in self.trades.values():
            inst = instr.get(t["symbol"])
            mid, _ = self._mid(t["symbol"])
            q = self._q2usd(inst, mid, self.now)
            upl += (mid - t["entry_price"]) * t["units"] * q - t.get("financing", 0.0)
            margin += abs(t["units"]) * mid * q * inst.margin_rate
        nav = self.balance + upl
        return Account(self.balance, nav, margin, nav - margin)

    def candles(self, symbol, timeframe, count=500):
        return self.feed.candles(symbol, timeframe, count, self.now)

    def quotes(self, symbols):
        out = {}
        for s in symbols:
            mid, hour = self._mid(s)
            hs = 0.5 * instr.get(s).spread * instr.spread_multiplier(hour)
            out[s] = (mid - hs, mid + hs)
        return out

    def open_trades(self):
        return [BrokerTrade(tid, t["symbol"], t["units"], t["entry_price"], pd.Timestamp(t["open_time"]), t["stop"],
                            tag=t.get("tag", ""), comment=t.get("comment", "")) for tid, t in self.trades.items()]

    def market_order(self, symbol, units, stop_price, tag="", comment=""):
        inst = instr.get(symbol)
        mid, hour = self._mid(symbol)
        hs = 0.5 * inst.spread * instr.spread_multiplier(hour)
        px = mid + hs + inst.slippage if units > 0 else mid - hs - inst.slippage
        if (units > 0 and stop_price >= px) or (units < 0 and stop_price <= px):
            raise OrderRejected("STOP_LOSS_ON_FILL_LOSS: stop on the wrong side of the fill")
        tid = str(self.next_id)
        self.next_id += 1
        self.trades[tid] = dict(symbol=symbol, units=int(units), entry_price=px, open_time=str(self.now),
                                stop=float(stop_price), tag=tag, comment=comment, financing=0.0)
        self._save()
        return Fill(tid, px, int(units))

    def set_stop(self, trade_id, stop_price, symbol=None):
        self.trades[trade_id]["stop"] = float(stop_price)
        self._save()

    def close_trade(self, trade_id):
        t = self.trades[trade_id]
        inst = instr.get(t["symbol"])
        mid, hour = self._mid(t["symbol"])
        hs = 0.5 * inst.spread * instr.spread_multiplier(hour)
        px = mid - hs - inst.slippage if t["units"] > 0 else mid + hs + inst.slippage
        self._close(trade_id, px, self.now, "signal")
        self._save()
        return px

    # ------------------------------------------------------------ persistence
    def _save(self):
        if not self.state_path:
            return
        self.state_path.write_text(json.dumps(dict(balance=self.balance, trades=self.trades, closed=self.closed,
                                                   next_id=self.next_id, last_check=str(self.last_check)), default=str))

    def _load(self):
        s = json.loads(self.state_path.read_text())
        self.balance, self.trades, self.closed, self.next_id = s["balance"], s["trades"], s["closed"], s["next_id"]
        self.last_check = pd.Timestamp(s["last_check"]) if s.get("last_check") not in (None, "None") else None
