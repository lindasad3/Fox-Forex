"""Broker abstraction used by the live agent."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Account:
    balance: float
    nav: float               # equity incl. unrealised P&L
    margin_used: float
    margin_available: float
    currency: str = "USD"


@dataclass
class BrokerTrade:
    trade_id: str
    symbol: str              # internal symbol, e.g. "EURUSD"
    units: int               # signed: >0 long, <0 short
    entry_price: float
    open_time: pd.Timestamp
    stop: float | None
    unrealized_pl: float = 0.0
    tag: str = ""
    comment: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def direction(self) -> int:
        return 1 if self.units > 0 else -1


@dataclass
class Fill:
    trade_id: str
    price: float
    units: int


class OrderRejected(Exception):
    pass


class Broker(ABC):
    name = "abstract"

    @abstractmethod
    def account(self) -> Account: ...

    @abstractmethod
    def candles(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        """Complete (closed) mid candles, index = bar open time (UTC)."""

    @abstractmethod
    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        """symbol -> (bid, ask)"""

    @abstractmethod
    def open_trades(self) -> list[BrokerTrade]: ...

    @abstractmethod
    def market_order(self, symbol: str, units: int, stop_price: float, tag: str, comment: str) -> Fill:
        """Signed units. A server-side stop-loss MUST be attached on fill."""

    @abstractmethod
    def set_stop(self, trade_id: str, stop_price: float) -> None: ...

    @abstractmethod
    def close_trade(self, trade_id: str) -> float: ...

    def exit_price(self, trade_id: str) -> float | None:
        """Actual closing price of a trade closed on the server (e.g. by its
        stop). None if the broker cannot tell; the agent then uses the stop."""
        return None
