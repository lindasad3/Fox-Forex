"""MetaTrader 5 adapter (official `MetaTrader5` Python package).

Requirements on the machine that runs the agent:
  * Windows, Python 3.11/3.12 64-bit, `pip install MetaTrader5 tzdata`;
  * the MT5 terminal installed, running and logged in to the account,
    with "Algo Trading" enabled (toolbar button).

What this adapter takes care of:
  * Server time -> UTC. MT5 timestamps are in the broker's server time zone
    (often UTC+2 / UTC+3). The offset is measured from a fresh tick; when the
    market is closed, the usual "New York close" convention is used. A
    sanity check refuses to act if bars would end up in the future.
  * Units <-> lots (contract size, volume_min, volume_step).
  * Account currency: equity is converted to USD (the agent's unit).
  * Broker symbol names (EURUSD, EURUSD.pro, EURUSDm...): resolved
    automatically or via `symbol_map`.
  * Demo/real guard: in 'practice' mode the adapter refuses a REAL account.
  * Our positions are recognised by their magic number; every order carries
    its stop-loss.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import pandas as pd

from .. import instruments as instr
from .base import Account, Broker, BrokerTrade, Fill, OrderRejected

log = logging.getLogger("foxforex.mt5")

DEMO, CONTEST, REAL = 0, 1, 2
RETRY_CODES = {10004, 10020, 10021}  # requote, price changed, off quotes
OK_CODES = {10009, 10010}            # done, done partial
INVALID_FILL = 10030                 # filling mode not supported for this symbol


def _ny_close_offset(now_utc: datetime) -> int:
    """Typical FX server time: UTC+2 in winter, UTC+3 during US daylight saving."""
    from zoneinfo import ZoneInfo

    ny = now_utc.astimezone(ZoneInfo("America/New_York"))
    return 3 if ny.utcoffset().total_seconds() == -4 * 3600 else 2


class MT5Broker(Broker):
    name = "mt5"

    def __init__(self, mt5=None, *, require: str = "demo", magic: int = 20261210, deviation_points: int = 20,
                 symbol_map: dict | None = None, server_utc_offset: int | None = None,
                 login: int | None = None, password: str | None = None, server: str | None = None,
                 path: str | None = None, clock=time.time, sleep=time.sleep, connect_timeout_s: float = 90.0):
        if mt5 is None:
            try:
                import MetaTrader5 as mt5  # noqa: N813
            except ImportError as exc:  # pragma: no cover - Windows only
                raise SystemExit("Package MetaTrader5 introuvable: `pip install MetaTrader5 tzdata` (Windows)") from exc
        self.mt5 = mt5
        self.magic = int(magic)
        self.deviation = int(deviation_points)
        self.symbol_map = dict(symbol_map or {})
        self.fixed_offset = server_utc_offset
        self.clock = clock
        self.sleep = sleep
        self._fill_override: dict[str, int] = {}
        kw = {}
        if path:
            kw["path"] = path
        if login:
            kw.update(login=int(login), password=password or "", server=server or "")
        if not mt5.initialize(**kw):
            raise SystemExit(f"MT5 initialize() a échoué: {mt5.last_error()} - le terminal MT5 est-il installé et ouvert ?")
        # initialize() may have just started the terminal (e.g. after a VPS
        # reboot): give it time to log in to the trade server.
        waited = 0.0
        while True:
            acc, term = mt5.account_info(), mt5.terminal_info()
            if acc is not None and (term is None or getattr(term, "connected", True)):
                break
            if waited >= connect_timeout_s:
                raise SystemExit(f"MT5: terminal non connecté au serveur du courtier après {waited:.0f} s "
                                 f"({mt5.last_error()}) - vérifiez l'identifiant démo et « Enregistrer le mot de passe »")
            sleep(5.0)
            waited += 5.0
        want = {"demo": DEMO, "real": REAL}[require]
        if acc.trade_mode != want:
            kind = {DEMO: "DEMO", CONTEST: "CONCOURS", REAL: "REEL"}.get(acc.trade_mode, str(acc.trade_mode))
            raise SystemExit(f"Sécurité: le terminal est connecté à un compte {kind} (login {acc.login}) "
                             f"alors que ce mode exige un compte {'DEMO' if want == DEMO else 'REEL'}. Rien n'a été fait.")
        if term is not None and not term.trade_allowed:
            raise SystemExit("MT5: le bouton « Trading Algo » est désactivé dans le terminal - activez-le.")
        if not getattr(acc, "trade_expert", True):
            raise SystemExit("MT5: le courtier interdit le trading algorithmique sur ce compte (trade_expert = False).")
        self.login = acc.login
        self._resolved: dict[str, str] = {}
        self._offset: int | None = None
        self._offset_at = 0.0

    # ---------------------------------------------------------------- helpers
    def sym(self, symbol: str) -> str:
        """Internal symbol (EURUSD) -> broker symbol (EURUSD, EURUSD.pro...)."""
        if symbol in self._resolved:
            return self._resolved[symbol]
        cands = [self.symbol_map[symbol]] if symbol in self.symbol_map else [symbol]
        if symbol not in self.symbol_map:
            more = self.mt5.symbols_get(group=f"{symbol}*") or ()
            cands += sorted((s.name for s in more if s.name != symbol), key=len)
        for name in cands:
            info = self.mt5.symbol_info(name)
            if info is None:
                continue
            if not info.visible and not self.mt5.symbol_select(name, True):
                continue
            if getattr(info, "trade_mode", 4) == 0:  # SYMBOL_TRADE_MODE_DISABLED
                continue
            self._resolved[symbol] = name
            if name != symbol:
                log.info("symbol %s -> %s", symbol, name)
            return name
        raise OrderRejected(f"symbole {symbol} introuvable chez ce courtier (renseignez symbol_map)")

    def internal(self, broker_symbol: str) -> str:
        for k, v in self._resolved.items():
            if v == broker_symbol:
                return k
        base = broker_symbol[:6].upper()
        return base if base in instr.INSTRUMENTS else broker_symbol

    @staticmethod
    def market_open_utc(now_utc: datetime) -> bool:
        """FX majors tick continuously Sun 22:00 -> Fri 21:00 UTC (outside the rollover)."""
        d, h = now_utc.weekday(), now_utc.hour
        if d == 5 or (d == 4 and h >= 21) or (d == 6 and h < 22):
            return False
        return h not in (21, 22)

    def server_offset_hours(self) -> int:
        """Hours to subtract from MT5 timestamps to get UTC.

        Measured only while the market is open, from EURUSD and GBPUSD ticks
        that must agree and sit within 5 minutes of a whole-hour offset (a
        stale tick could otherwise fake an offset). Otherwise: last measured
        value, else the New-York-close convention (UTC+2 / UTC+3)."""
        if self.fixed_offset is not None:
            return int(self.fixed_offset)
        now = self.clock()
        if self._offset is not None and now - self._offset_at < 600:
            return self._offset
        now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
        if self.market_open_utc(now_dt):
            est = []
            for s in ("EURUSD", "GBPUSD"):
                try:
                    tick = self._tick(self.sym(s))
                except OrderRejected:
                    tick = None
                if tick is None:
                    continue
                raw = (tick.time - now) / 3600.0
                if abs(raw - round(raw)) * 3600 < 300 and -12 <= round(raw) <= 14:
                    est.append(round(raw))
            if len(est) == 2 and est[0] == est[1]:
                self._offset, self._offset_at = est[0], now
                return est[0]
        if self._offset is not None:
            return self._offset
        return _ny_close_offset(now_dt)

    def _tick(self, name: str):
        for _ in range(4):
            t = self.mt5.symbol_info_tick(name)
            if t is not None and t.bid > 0:
                return t
            self.sleep(2.0)
        return None

    def _to_utc(self, server_epoch) -> pd.Timestamp:
        return pd.to_datetime(server_epoch, unit="s", utc=True) - pd.Timedelta(hours=self.server_offset_hours())

    def _ccy_to_usd(self, ccy: str) -> float:
        if ccy == "USD":
            return 1.0
        for name, inv in ((f"{ccy}USD", False), (f"USD{ccy}", True)):
            try:
                tick = self._tick(self.sym(name))
            except OrderRejected:
                continue
            if tick is not None and tick.bid > 0:
                mid = (tick.bid + tick.ask) / 2
                return 1 / mid if inv else mid
        raise OrderRejected(f"impossible de convertir la devise du compte {ccy} en USD")

    def _filling(self, info) -> int:
        if info.name in self._fill_override:
            return self._fill_override[info.name]
        fm = getattr(info, "filling_mode", 0)
        if fm & 1:
            return self.mt5.ORDER_FILLING_FOK
        if fm & 2:
            return self.mt5.ORDER_FILLING_IOC
        return self.mt5.ORDER_FILLING_RETURN

    def _lots(self, info, units: int) -> float:
        lots = abs(units) / info.trade_contract_size
        step = info.volume_step
        lots = int(lots / step + 1e-9) * step
        lots = min(round(lots, 8), info.volume_max)
        if lots < info.volume_min - 1e-12:
            raise OrderRejected(f"{abs(units)} unités < minimum {info.volume_min} lot")
        return lots

    def _send(self, req: dict):
        fills = [f for f in (self.mt5.ORDER_FILLING_FOK, self.mt5.ORDER_FILLING_IOC, self.mt5.ORDER_FILLING_RETURN)
                 if f != req.get("type_filling")]
        requotes = 0
        while True:
            res = self.mt5.order_send(req)
            if res is None:
                raise OrderRejected(f"order_send: {self.mt5.last_error()}")
            if res.retcode in OK_CODES:
                if "type_filling" in req:  # remember what this broker accepts
                    self._fill_override[req["symbol"]] = req["type_filling"]
                return res
            if res.retcode == INVALID_FILL and "type_filling" in req and fills:
                log.info("%s: filling mode %s refused, trying %s", req["symbol"], req["type_filling"], fills[0])
                req["type_filling"] = fills.pop(0)
                continue
            if res.retcode in RETRY_CODES and requotes < 2 and "price" in req:
                requotes += 1
                tick = self.mt5.symbol_info_tick(req["symbol"])
                req["price"] = tick.ask if req["type"] == self.mt5.ORDER_TYPE_BUY else tick.bid
                continue
            raise OrderRejected(f"retcode {res.retcode}: {getattr(res, 'comment', '')}")

    def diagnostics(self, symbols: list[str]) -> dict:
        """Everything worth checking before the first run (places no order)."""
        a = self.mt5.account_info()
        t = self.mt5.terminal_info()
        out = {"login": a.login, "server": getattr(a, "server", ""), "currency": a.currency,
               "trade_mode": {DEMO: "DEMO", CONTEST: "CONTEST", REAL: "REAL"}.get(a.trade_mode, a.trade_mode),
               "balance": a.balance, "equity": a.equity, "leverage": getattr(a, "leverage", None),
               "terminal": {"company": getattr(t, "company", None), "path": getattr(t, "path", None),
                            "connected": getattr(t, "connected", None), "algo_trading": getattr(t, "trade_allowed", None)},
               "server_utc_offset_hours": self.server_offset_hours(), "symbols": {}}
        for s in symbols:
            try:
                name = self.sym(s)
                i = self.mt5.symbol_info(name)
                t = self.mt5.symbol_info_tick(name)
                out["symbols"][s] = {"broker_name": name, "contract_size": i.trade_contract_size,
                                     "volume_min": i.volume_min, "volume_step": i.volume_step,
                                     "min_units": int(round(i.volume_min * i.trade_contract_size)),
                                     "digits": i.digits, "stops_level_points": i.trade_stops_level,
                                     "spread_pips": round((t.ask - t.bid) / instr.get(s).pip, 2) if t else None}
            except Exception as exc:  # report, never raise, in diagnostics
                out["symbols"][s] = {"error": str(exc)}
        try:
            d1 = self.candles(symbols[0], "D1", 400)
            out["d1_bars_available"] = len(d1)
            out["last_complete_D1_bar_utc"] = str(d1.index[-1]) if len(d1) else None
        except Exception as exc:
            out["d1_bars_available"] = 0
            out["last_complete_D1_bar_utc"] = f"error: {exc}"
        return out

    # ---------------------------------------------------------------- reads
    def account(self) -> Account:
        a = self.mt5.account_info()
        k = self._ccy_to_usd(a.currency)
        return Account(balance=a.balance * k, nav=a.equity * k, margin_used=a.margin * k,
                       margin_available=a.margin_free * k, currency="USD")

    def candles(self, symbol: str, timeframe: str, count: int = 500) -> pd.DataFrame:
        from ..data import clean, resample

        hours = {"H1": 1, "H4": 4, "D1": 24}[timeframe]
        n = int(count * hours * 1.45) + 48
        name = self.sym(symbol)
        rates = self.mt5.copy_rates_from_pos(name, self.mt5.TIMEFRAME_H1, 0, n)
        for _ in range(12):  # a freshly started terminal downloads history in the background
            if rates is not None and len(rates) >= n:
                break
            self.sleep(5.0)
            again = self.mt5.copy_rates_from_pos(name, self.mt5.TIMEFRAME_H1, 0, n)
            grew = again is not None and (rates is None or len(again) > len(rates))
            rates = again if again is not None else rates
            if not grew and rates is not None and len(rates) > 0:
                break  # nothing more coming: the server has no deeper history
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"pas d'historique H1 pour {symbol}: {self.mt5.last_error()}")
        df = pd.DataFrame({
            "open": rates["open"], "high": rates["high"], "low": rates["low"], "close": rates["close"],
            "volume": rates["tick_volume"].astype(float),
        }, index=self._to_utc(rates["time"]))
        now = pd.Timestamp(self.clock(), unit="s", tz="UTC")
        df = df[df.index + pd.Timedelta(hours=1) <= now]  # drop the forming H1 bar
        if len(df) and df.index[-1] > now:
            raise RuntimeError("décalage horaire serveur incohérent: barres dans le futur")
        h1 = clean(df, symbol)
        out = resample(h1, timeframe)
        if out.empty:
            return out
        end = out.index + pd.Timedelta(hours=hours)
        return out[end <= h1.index[-1] + pd.Timedelta(hours=1)].iloc[-count:]

    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        out = {}
        for s in symbols:
            t = self._tick(self.sym(s))
            if t is not None:
                out[s] = (float(t.bid), float(t.ask))
        return out

    def open_trades(self) -> list[BrokerTrade]:
        pos = self.mt5.positions_get()
        if pos is None:
            raise RuntimeError(f"positions_get: {self.mt5.last_error()}")
        out = []
        for p in pos:
            units = int(round(p.volume * (self.mt5.symbol_info(p.symbol).trade_contract_size)))
            out.append(BrokerTrade(
                trade_id=str(p.ticket), symbol=self.internal(p.symbol),
                units=units if p.type == self.mt5.POSITION_TYPE_BUY else -units,
                entry_price=float(p.price_open), open_time=self._to_utc(p.time),
                stop=float(p.sl) if p.sl else None, unrealized_pl=float(p.profit),
                tag="foxforex" if p.magic == self.magic else "", comment=p.comment or "",
            ))
        return out

    def exit_price(self, trade_id: str) -> float | None:
        """Actual closing price of a position (stop-outs included)."""
        deals = self.mt5.history_deals_get(position=int(trade_id))
        if not deals:
            return None
        outs = [d for d in deals if d.entry in (1, 3)]  # DEAL_ENTRY_OUT / OUT_BY
        if not outs:
            return None
        vol = sum(d.volume for d in outs)
        return sum(d.price * d.volume for d in outs) / vol if vol else None

    # ---------------------------------------------------------------- writes
    def market_order(self, symbol: str, units: int, stop_price: float, tag: str = "foxforex", comment: str = "") -> Fill:
        name = self.sym(symbol)
        info = self.mt5.symbol_info(name)
        tick = self._tick(name)
        if tick is None:
            raise OrderRejected(f"pas de cotation pour {name}")
        buy = units > 0
        price = tick.ask if buy else tick.bid
        sl = round(stop_price, info.digits)
        min_dist = info.trade_stops_level * info.point
        if (buy and sl >= price - min_dist) or (not buy and sl <= price + min_dist):
            raise OrderRejected(f"stop {sl} trop proche ou du mauvais côté (prix {price})")
        lots = self._lots(info, units)
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": name, "volume": lots,
            "type": self.mt5.ORDER_TYPE_BUY if buy else self.mt5.ORDER_TYPE_SELL,
            "price": price, "sl": sl, "tp": 0.0, "deviation": self.deviation, "magic": self.magic,
            "comment": (tag or "foxforex")[:25], "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self._filling(info),
        }
        res = self._send(req)
        # position ticket: in hedging mode it equals the opening order ticket
        pos = None
        for p in self.mt5.positions_get(symbol=name) or ():
            if p.magic == self.magic and (p.ticket == res.order or getattr(p, "identifier", None) == res.order):
                pos = p
        if pos is None:
            mine = [p for p in (self.mt5.positions_get(symbol=name) or ()) if p.magic == self.magic]
            if not mine:
                raise OrderRejected("ordre exécuté mais position introuvable - vérifiez le terminal")
            pos = max(mine, key=lambda p: p.time)
        # some servers return price/volume 0 for market execution: use the position
        fill_price = float(res.price) or float(pos.price_open)
        filled_units = int(round((res.volume or lots) * info.trade_contract_size))
        return Fill(trade_id=str(pos.ticket), price=fill_price, units=filled_units if buy else -filled_units)

    def set_stop(self, trade_id: str, stop_price: float, symbol: str | None = None) -> None:
        pos = self.mt5.positions_get(ticket=int(trade_id))
        if not pos:
            raise OrderRejected(f"position {trade_id} introuvable")
        p = pos[0]
        info = self.mt5.symbol_info(p.symbol)
        self._send({"action": self.mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                    "sl": round(stop_price, info.digits), "tp": p.tp or 0.0, "magic": self.magic})

    def close_trade(self, trade_id: str) -> float:
        pos = self.mt5.positions_get(ticket=int(trade_id))
        if not pos:
            raise OrderRejected(f"position {trade_id} introuvable")
        p = pos[0]
        info = self.mt5.symbol_info(p.symbol)
        tick = self.mt5.symbol_info_tick(p.symbol)
        is_buy = p.type == self.mt5.POSITION_TYPE_BUY
        req = {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": p.symbol, "volume": p.volume, "position": p.ticket,
            "type": self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY,
            "price": tick.bid if is_buy else tick.ask, "deviation": self.deviation, "magic": self.magic,
            "comment": "foxforex close", "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(info),
        }
        return float(self._send(req).price)
