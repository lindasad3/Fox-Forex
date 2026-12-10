"""File transport to MetaTrader 5 through the FoxBridge MQL5 script.

The official `MetaTrader5` Python package talks to the terminal over an IPC
link that times out (-10005) on recent terminal builds. FoxBridge.mq5 runs
inside the terminal instead and answers requests exchanged as files in the
terminal's Common\\Files\\FoxBridge folder. This class exposes the subset of
the official package's API used by MT5Broker, so the adapter (and all its
tests) stays the same whatever the transport.

Request : req_<id>.txt   key=value lines, written then renamed (atomic)
Answer  : resp_<id>.txt  JSON; for "rates" a JSON header line + CSV rows
"""
from __future__ import annotations

import io
import itertools
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

RATE_DTYPE = [("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
              ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")]


def default_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "MetaQuotes" / "Terminal" / "Common" / "Files" / "FoxBridge"


class FileBridgeMT5:
    # same values as the official package (they mirror the MQL5 enums)
    TIMEFRAME_H1 = 16385
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2

    def __init__(self, directory: str | Path | None = None, timeout: float = 60.0, start_timeout: float = 300.0):
        self.dir = Path(directory) if directory else default_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.start_timeout = start_timeout
        self._prefix = f"{int(time.time() * 1000) % 10**12:012d}"
        self._seq = itertools.count()
        self._err = (1, "Success")
        for stale in self.dir.glob("resp_*.txt"):  # answers nobody will read
            stale.unlink(missing_ok=True)

    # ------------------------------------------------------------ transport
    def _call(self, cmd: str, timeout: float | None = None, **params) -> str | None:
        rid = f"{self._prefix}{next(self._seq):06d}"
        lines = [f"cmd={cmd}"] + [f"{k}={v}" for k, v in params.items() if v is not None]
        tmp = self.dir / f"w_{rid}.tmp"
        tmp.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii", "replace"))
        req = self.dir / f"req_{rid}.txt"
        os.replace(tmp, req)
        resp = self.dir / f"resp_{rid}.txt"
        wait = self.timeout if timeout is None else timeout
        deadline = time.time() + wait
        while time.time() < deadline:
            if resp.exists():
                try:
                    text = resp.read_bytes().decode("latin-1")
                except OSError:  # still being renamed
                    time.sleep(0.05)
                    continue
                resp.unlink(missing_ok=True)
                self._err = (1, "Success")
                return text
            time.sleep(0.05)
        req.unlink(missing_ok=True)
        self._err = (-10005, f"FoxBridge: pas de réponse à '{cmd}' en {wait:.0f} s (script FoxBridge lancé dans MT5 ?)")
        return None

    def _json(self, cmd: str, **params):
        text = self._call(cmd, **params)
        if text is None:
            return None
        return json.loads(text.strip() or "null")

    @staticmethod
    def _ns(d):
        return SimpleNamespace(**d) if isinstance(d, dict) else None

    # ------------------------------------------------------------ session
    def initialize(self, **_ignored) -> bool:
        """Waits for the script to answer. Login, password and server are given
        to the terminal at start-up (config file), not here."""
        end = time.time() + self.start_timeout
        while time.time() < end:
            r = self._json("ping", timeout=min(15.0, max(1.0, end - time.time())))
            if r and r.get("ok"):
                self.build = r.get("build")
                return True
        self._err = (-10005, f"FoxBridge ne répond pas après {self.start_timeout:.0f} s")
        return False

    def shutdown(self, close_terminal: bool = False) -> bool:
        return self._json("quit", close_terminal="1" if close_terminal else "0", timeout=10) is not None

    def last_error(self):
        return self._err

    def account_info(self):
        d = self._json("account_info")
        return self._ns(d) if d and d.get("login") else None

    def terminal_info(self):
        return self._ns(self._json("terminal_info"))

    # ------------------------------------------------------------ symbols
    def symbols_get(self, group: str = "*"):
        return tuple(self._ns(d) for d in (self._json("symbols", group=group) or []))

    def symbol_info(self, name: str):
        return self._ns(self._json("symbol_info", name=name))

    def symbol_select(self, name: str, enable: bool = True) -> bool:
        return bool(self._json("symbol_select", name=name, enable="1" if enable else "0"))

    def symbol_info_tick(self, name: str):
        return self._ns(self._json("tick", name=name))

    def copy_rates_from_pos(self, name: str, timeframe: int, start: int, count: int):
        if timeframe != self.TIMEFRAME_H1 or start != 0:
            raise ValueError("FoxBridge serves H1 bars from the current one only")
        text = self._call("rates", name=name, count=int(count))
        if text is None:
            return None
        head, _, body = text.partition("\n")
        meta = json.loads(head.strip())
        if meta.get("n", -1) <= 0:
            self._err = (meta.get("err", -1), f"CopyRates {name}: {meta}")
            return None
        rows = [ln for ln in body.splitlines() if ln.strip()]
        arr = np.loadtxt(io.StringIO("\n".join(rows)), delimiter=",", ndmin=2)
        out = np.zeros(len(arr), dtype=RATE_DTYPE)
        for i, (field, _) in enumerate(RATE_DTYPE):
            out[field] = arr[:, i]
        return out

    # ------------------------------------------------------------ trading
    def positions_get(self, symbol: str | None = None, ticket: int | None = None):
        d = self._json("positions", symbol=symbol, ticket=ticket)
        return None if d is None else tuple(self._ns(p) for p in d)

    def history_deals_get(self, position: int | None = None):
        d = self._json("deals", position=position)
        return None if d is None else tuple(self._ns(x) for x in d)

    def order_send(self, request: dict):
        keys = ("action", "symbol", "volume", "type", "price", "sl", "tp", "deviation", "magic", "comment",
                "type_time", "type_filling", "position")
        params = {k: (repr(float(request[k])) if isinstance(request[k], float) else request[k])
                  for k in keys if k in request and request[k] is not None}
        d = self._json("order_send", timeout=max(self.timeout, 90.0), **params)
        if d is None:
            return None
        if not d.get("sent") and not d.get("retcode"):
            self._err = (-2, f"OrderSend refusé par le terminal (erreur MQL5 {d.get('last_error')})")
            return None
        return SimpleNamespace(retcode=d["retcode"], order=d["order"], deal=d["deal"], price=d["price"],
                               volume=d["volume"], comment=d.get("comment", ""))
