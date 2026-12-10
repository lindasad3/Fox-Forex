"""Instrument specifications and the transaction-cost model.

Spreads are deliberately *conservative* retail values (OANDA-like standard
account, liquid hours), not the institutional top-of-book. Costs that are
underestimated in a backtest are the most common way a "profitable" system
loses money live, so when in doubt we round up.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Instrument:
    symbol: str           # internal name, e.g. "EURUSD"
    oanda: str            # broker name, e.g. "EUR_USD"
    base: str
    quote: str
    pip: float            # size of one pip in price units
    spread_pips: float    # typical retail spread during liquid hours (pips)
    slippage_pips: float  # extra adverse fill per market order / stop (pips)
    margin_rate: float    # e.g. 0.0333 = 1:30 (ESMA retail major pairs)

    @property
    def spread(self) -> float:
        return self.spread_pips * self.pip

    @property
    def slippage(self) -> float:
        return self.slippage_pips * self.pip


INSTRUMENTS: dict[str, Instrument] = {
    "EURUSD": Instrument("EURUSD", "EUR_USD", "EUR", "USD", 0.0001, 1.4, 0.3, 1 / 30),
    "GBPUSD": Instrument("GBPUSD", "GBP_USD", "GBP", "USD", 0.0001, 2.0, 0.4, 1 / 30),
    "USDJPY": Instrument("USDJPY", "USD_JPY", "USD", "JPY", 0.01, 1.6, 0.3, 1 / 30),
    "EURGBP": Instrument("EURGBP", "EUR_GBP", "EUR", "GBP", 0.0001, 2.0, 0.4, 1 / 30),
    "AUDUSD": Instrument("AUDUSD", "AUD_USD", "AUD", "USD", 0.0001, 1.6, 0.3, 1 / 20),
    "USDCHF": Instrument("USDCHF", "USD_CHF", "USD", "CHF", 0.0001, 2.0, 0.4, 1 / 30),
    # Gold: 1 "pip" = 0.01 USD. Retail spread ~ 35-50 cents in liquid hours.
    "XAUUSD": Instrument("XAUUSD", "XAU_USD", "XAU", "USD", 0.01, 45.0, 10.0, 1 / 20),
}

# Flat financing model, used only as a STRESS TEST (backtest financing="flat"):
# 2.5 %/yr of notional charged on every open position whatever its direction.
# The default model (rates.py) uses the policy-rate differential minus the
# broker mark-up, which can be a credit or a charge.
FINANCING_RATE_ANNUAL = 0.025

# Spread multiplier by UTC hour: the daily rollover (~21:00-23:00 UTC) has very
# wide spreads at retail brokers; the Asian session is somewhat wider too.
def spread_multiplier(hour_utc: int) -> float:
    if hour_utc in (21, 22):
        return 4.0
    if hour_utc in (23, 0):
        return 1.8
    if 1 <= hour_utc <= 5:
        return 1.3
    return 1.0


def get(symbol: str) -> Instrument:
    try:
        return INSTRUMENTS[symbol.upper().replace("_", "").replace("/", "")]
    except KeyError as exc:  # pragma: no cover - defensive
        raise KeyError(f"Unknown instrument {symbol!r}") from exc


def quote_to_usd(inst: Instrument, price: float, fx: dict[str, float] | None = None) -> float:
    """Value in USD of 1 unit of the quote currency.

    `price` is the instrument's own price; `fx` maps other symbols to prices
    and is only needed for crosses whose quote is neither USD nor the base
    (e.g. EURGBP needs GBPUSD).
    """
    if inst.quote == "USD":
        return 1.0
    if inst.base == "USD":
        return 1.0 / price
    fx = fx or {}
    direct = f"{inst.quote}USD"
    inverse = f"USD{inst.quote}"
    if direct in fx:
        return fx[direct]
    if inverse in fx:
        return 1.0 / fx[inverse]
    raise ValueError(f"Need {direct} or {inverse} price to convert {inst.symbol} P&L to USD")


def conversion_symbol(inst: Instrument) -> str | None:
    """Symbol whose price is needed to convert this instrument's P&L to USD."""
    if inst.quote == "USD" or inst.base == "USD":
        return None
    return f"{inst.quote}USD" if f"{inst.quote}USD" in INSTRUMENTS else f"USD{inst.quote}"
