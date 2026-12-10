"""OANDA v20 REST adapter.

Why OANDA for a 50 USD account: it accepts orders of ANY integer number of
units (1 unit = 0.00001 lot). With MetaTrader-style brokers the minimum is
0.01 lot = 1 000 units, and a 50-pip stop on 1 000 EURUSD units already
risks 5 USD = 10 % of the account: proper risk control is impossible there.

Endpoints used (https://developer.oanda.com/rest-live-v20/introduction/):
  GET  /v3/accounts/{id}/summary
  GET  /v3/instruments/{inst}/candles
  GET  /v3/accounts/{id}/pricing
  GET  /v3/accounts/{id}/openTrades
  POST /v3/accounts/{id}/orders                 (MARKET + stopLossOnFill)
  PUT  /v3/accounts/{id}/trades/{tid}/orders    (replace stop-loss)
  PUT  /v3/accounts/{id}/trades/{tid}/close
"""
from __future__ import annotations

import logging
import time

import pandas as pd
import requests

from .. import instruments as instr
from .base import Account, Broker, BrokerTrade, Fill, OrderRejected

log = logging.getLogger("foxforex.oanda")

HOSTS = {"practice": "https://api-fxpractice.oanda.com", "live": "https://api-fxtrade.oanda.com"}
GRAN = {"H1": "H1", "H4": "H4", "D1": "D"}
PRECISION = {"JPY": 3, "XAU": 3}


def price_str(symbol: str, price: float) -> str:
    inst = instr.get(symbol)
    digits = PRECISION.get(inst.quote, PRECISION.get(inst.base, 5))
    return f"{price:.{digits}f}"


class OandaBroker(Broker):
    name = "oanda"

    def __init__(self, token: str, account_id: str, env: str = "practice", session: requests.Session | None = None,
                 timeout: float = 20.0, retries: int = 3):
        if env not in HOSTS:
            raise ValueError("env must be 'practice' or 'live'")
        self.base = HOSTS[env]
        self.env = env
        self.account_id = account_id
        self.timeout = timeout
        self.retries = retries
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                               "Accept-Datetime-Format": "RFC3339"})

    # ------------------------------------------------------------- transport
    def _req(self, method: str, path: str, **kw) -> dict:
        url = self.base + path
        last = None
        for attempt in range(self.retries):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
            except requests.RequestException as exc:  # network blip -> retry
                last = exc
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise OrderRejected(f"{method} {path} -> HTTP {r.status_code}: {r.text[:500]}")
            return r.json()
        raise RuntimeError(f"{method} {path} failed after {self.retries} attempts: {last}")

    # ------------------------------------------------------------- reads
    def account(self) -> Account:
        a = self._req("GET", f"/v3/accounts/{self.account_id}/summary")["account"]
        return Account(balance=float(a["balance"]), nav=float(a["NAV"]), margin_used=float(a["marginUsed"]),
                       margin_available=float(a["marginAvailable"]), currency=a.get("currency", "USD"))

    def _raw_candles(self, symbol: str, granularity: str, count: int, to: str | None = None) -> pd.DataFrame:
        inst = instr.get(symbol).oanda
        params = {"granularity": granularity, "price": "M", "count": min(int(count), 5000),
                  "dailyAlignment": 20, "alignmentTimezone": "UTC"}
        if to:
            params["to"] = to
        js = self._req("GET", f"/v3/instruments/{inst}/candles", params=params)
        rows = [
            (pd.Timestamp(c["time"]), float(c["mid"]["o"]), float(c["mid"]["h"]), float(c["mid"]["l"]),
             float(c["mid"]["c"]), float(c.get("volume", 0)))
            for c in js.get("candles", []) if c.get("complete")
        ]
        df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]).set_index("time")
        df.index = pd.to_datetime(df.index, utc=True)
        return df

    def candles(self, symbol: str, timeframe: str, count: int = 500) -> pd.DataFrame:
        """Bars are rebuilt from H1 candles with the SAME cleaning/resampling
        code as the research data, so live bars == backtest bars (OANDA's own
        D candles would contain a 2-hour Friday-evening stub)."""
        from ..data import clean, resample

        hours = {"H1": 1, "H4": 4, "D1": 24}[timeframe]
        need = int(count * hours * 1.45) + 48  # weekends/holidays have no H1 bars
        chunks, to = [], None
        while need > 0:
            df = self._raw_candles(symbol, "H1", min(need, 5000), to)
            if df.empty:
                break
            chunks.append(df)
            need -= len(df)
            to = df.index[0].isoformat()
            if len(df) < 100:
                break
        if not chunks:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        h1 = pd.concat(chunks[::-1])
        h1 = clean(h1[~h1.index.duplicated()], symbol)
        out = resample(h1, timeframe)
        # the last aggregated bar may still be forming: keep only finished ones
        end = out.index + pd.Timedelta(hours=hours)
        return out[end <= h1.index[-1] + pd.Timedelta(hours=1)].iloc[-count:]

    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        names = ",".join(instr.get(s).oanda for s in symbols)
        js = self._req("GET", f"/v3/accounts/{self.account_id}/pricing", params={"instruments": names})
        out = {}
        for p in js.get("prices", []):
            sym = p["instrument"].replace("_", "")
            out[sym] = (float(p["closeoutBid"]), float(p["closeoutAsk"]))
        return out

    def open_trades(self) -> list[BrokerTrade]:
        js = self._req("GET", f"/v3/accounts/{self.account_id}/openTrades")
        out = []
        for t in js.get("trades", []):
            sl = t.get("stopLossOrder") or {}
            ce = t.get("clientExtensions") or {}
            out.append(BrokerTrade(
                trade_id=str(t["id"]), symbol=t["instrument"].replace("_", ""), units=int(float(t["currentUnits"])),
                entry_price=float(t["price"]), open_time=pd.Timestamp(t["openTime"]),
                stop=float(sl["price"]) if sl.get("price") else None,
                unrealized_pl=float(t.get("unrealizedPL", 0.0)), tag=ce.get("tag", ""), comment=ce.get("comment", ""),
            ))
        return out

    def exit_price(self, trade_id: str) -> float | None:
        try:
            t = self._req("GET", f"/v3/accounts/{self.account_id}/trades/{trade_id}")["trade"]
        except Exception:  # informational only
            return None
        px = t.get("averageClosePrice")
        return float(px) if px else None

    # ------------------------------------------------------------- writes
    def market_order(self, symbol: str, units: int, stop_price: float, tag: str, comment: str) -> Fill:
        if units == 0:
            raise ValueError("units must be non-zero")
        body = {"order": {
            "type": "MARKET", "instrument": instr.get(symbol).oanda, "units": str(int(units)),
            "timeInForce": "FOK", "positionFill": "OPEN_ONLY",
            "stopLossOnFill": {"price": price_str(symbol, stop_price), "timeInForce": "GTC"},
            "tradeClientExtensions": {"tag": tag[:128], "comment": comment[:128]},
        }}
        js = self._req("POST", f"/v3/accounts/{self.account_id}/orders", json=body)
        fill = js.get("orderFillTransaction")
        if not fill or "tradeOpened" not in fill:
            reason = (js.get("orderCancelTransaction") or {}).get("reason", "unknown")
            raise OrderRejected(f"order not filled: {reason}")
        to = fill["tradeOpened"]
        return Fill(trade_id=str(to["tradeID"]), price=float(fill["price"]), units=int(float(to["units"])))

    def set_stop(self, trade_id: str, stop_price: float, symbol: str | None = None) -> None:
        price = price_str(symbol, stop_price) if symbol else f"{stop_price:.5f}"
        self._req("PUT", f"/v3/accounts/{self.account_id}/trades/{trade_id}/orders",
                  json={"stopLoss": {"price": price, "timeInForce": "GTC"}})

    def close_trade(self, trade_id: str) -> float:
        js = self._req("PUT", f"/v3/accounts/{self.account_id}/trades/{trade_id}/close", json={"units": "ALL"})
        fill = js.get("orderFillTransaction") or {}
        return float(fill.get("price", "nan"))
