"""Minimal stand-in for the official `MetaTrader5` package (Windows-only), with
the same function names, constants and record shapes, so the adapter can be
tested on any OS. Server time = UTC + `offset` hours, symbols carry a ".pro"
suffix, the account is in EUR: the three classic traps."""
from __future__ import annotations

from collections import namedtuple

import numpy as np

TIMEFRAME_H1 = 16385
ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
ORDER_TIME_GTC = 0
ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2

Account = namedtuple("Account", "login server currency trade_mode balance equity margin margin_free leverage "
                                 "trade_expert")
Terminal = namedtuple("Terminal", "trade_allowed connected company path")
SymbolInfo = namedtuple("SymbolInfo", "name visible trade_mode digits point trade_contract_size volume_min "
                                      "volume_max volume_step trade_stops_level filling_mode")
Tick = namedtuple("Tick", "time bid ask")
Result = namedtuple("Result", "retcode order deal price volume comment")
Position = namedtuple("Position", "ticket identifier time type magic volume price_open sl tp profit symbol comment")
Deal = namedtuple("Deal", "position_id entry price volume")

RATE_DTYPE = [("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
              ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")]


class FakeMT5:
    def __init__(self, now_utc: float, offset_hours=2, trade_mode=0, currency="EUR", equity=100_000.0,
                 trade_allowed=True, seed=3, connect_after=0, trade_expert=True, accepted_fills=(0, 1, 2),
                 zero_price_fills=False):
        self.__dict__.update({k: v for k, v in globals().items() if k.isupper()})
        self.now = now_utc
        self.offset = offset_hours
        self.acc = Account(5012345, "Broker-Demo", currency, trade_mode, equity, equity, 0.0, equity, 30, trade_expert)
        self.term = Terminal(trade_allowed, True, "Broker Ltd", r"C:\Program Files\MetaTrader 5")
        self.connect_after = connect_after      # account_info() is None for this many calls (terminal starting)
        self.accepted_fills = accepted_fills    # filling modes the server accepts
        self.zero_price_fills = zero_price_fills
        self.prices = {"EURUSD.pro": 1.10, "GBPUSD.pro": 1.27, "USDJPY.pro": 150.0, "EURGBP.pro": 0.866}
        self.positions: dict[int, Position] = {}
        self.deals: list[Deal] = []
        self.sent: list[dict] = []
        self.next_ticket = 1000
        self.requotes = 0
        self.rng = np.random.default_rng(seed)
        self._rates = {}

    # --- session
    def initialize(self, **kw):
        self.init_kw = kw
        return True

    def last_error(self):
        return (1, "Success")

    def account_info(self):
        if self.connect_after > 0:
            self.connect_after -= 1
            return None
        return self.acc

    def terminal_info(self):
        return self.term

    # --- symbols
    def symbols_get(self, group="*"):
        stem = group.rstrip("*")
        return tuple(self.symbol_info(n) for n in self.prices if n.startswith(stem))

    def symbol_info(self, name):
        if name not in self.prices:
            return None
        jpy = "JPY" in name
        return SymbolInfo(name, True, 4, 3 if jpy else 5, 0.001 if jpy else 0.00001, 100000.0, 0.01, 100.0, 0.01, 10, 1)

    def symbol_select(self, name, enable=True):
        return name in self.prices

    def symbol_info_tick(self, name):
        if name not in self.prices:
            return None
        p = self.prices[name]
        sp = 0.012 if "JPY" in name else 0.00012
        return Tick(int(self.now + self.offset * 3600) - 2, p - sp / 2, p + sp / 2)

    # --- history (server time!)
    def copy_rates_from_pos(self, name, tf, start, count):
        if name not in self._rates:
            n = 6000
            end_utc = int(self.now // 3600) * 3600  # current (forming) hour
            t_utc = end_utc - 3600 * np.arange(n)[::-1]
            ts = t_utc.astype("datetime64[s]").astype(object)
            keep = np.array([not (d.weekday() == 5 or (d.weekday() == 6 and d.hour < 21) or
                                  (d.weekday() == 4 and d.hour >= 22)) for d in ts])
            t_utc = t_utc[keep]
            p0 = self.prices[name]
            c = p0 * np.exp(np.cumsum(self.rng.normal(0, 0.0015, len(t_utc))))
            c *= p0 / c[-1]
            o = np.r_[c[0], c[:-1]]
            arr = np.zeros(len(t_utc), dtype=RATE_DTYPE)
            arr["time"] = t_utc + self.offset * 3600
            arr["open"], arr["close"] = o, c
            arr["high"] = np.maximum(o, c) * 1.0006
            arr["low"] = np.minimum(o, c) * 0.9994
            arr["tick_volume"] = 100
            self._rates[name] = arr
        a = self._rates[name]
        return a[max(0, len(a) - start - count): len(a) - start]

    # --- trading
    def order_send(self, req):
        self.sent.append(dict(req))
        if self.requotes:
            self.requotes -= 1
            return Result(10004, 0, 0, 0.0, 0.0, "Requote")
        if req["action"] == TRADE_ACTION_DEAL and req.get("type_filling") not in self.accepted_fills:
            return Result(10030, 0, 0, 0.0, 0.0, "Unsupported filling mode")
        if req["action"] == TRADE_ACTION_SLTP:
            p = self.positions[req["position"]]
            self.positions[p.ticket] = p._replace(sl=req["sl"])
            return Result(10009, 0, 0, 0.0, 0.0, "done")
        tick = self.symbol_info_tick(req["symbol"])
        price = tick.ask if req["type"] == ORDER_TYPE_BUY else tick.bid
        self.next_ticket += 1
        if "position" in req:  # closing deal
            p = self.positions.pop(req["position"])
            self.deals.append(Deal(p.ticket, 1, price, p.volume))
            return Result(10009, self.next_ticket, self.next_ticket, price, p.volume, "done")
        t = self.next_ticket
        self.positions[t] = Position(t, t, int(self.now + self.offset * 3600),
                                     POSITION_TYPE_BUY if req["type"] == ORDER_TYPE_BUY else POSITION_TYPE_SELL,
                                     req["magic"], req["volume"], price, req["sl"], 0.0, 0.0, req["symbol"], req["comment"])
        self.deals.append(Deal(t, 0, price, req["volume"]))
        if self.zero_price_fills:
            return Result(10009, t, t, 0.0, 0.0, "done")
        return Result(10009, t, t, price, req["volume"], "done")

    def positions_get(self, symbol=None, ticket=None):
        ps = list(self.positions.values())
        if symbol:
            ps = [p for p in ps if p.symbol == symbol]
        if ticket is not None:
            ps = [p for p in ps if p.ticket == ticket]
        return tuple(ps)

    def history_deals_get(self, position=None):
        return tuple(d for d in self.deals if d.position_id == position)

    def stop_out(self, ticket):
        """Simulate the server closing a position at its stop."""
        p = self.positions.pop(ticket)
        self.deals.append(Deal(ticket, 1, p.sl, p.volume))
