"""Risk management. Shared by the backtester and the live agent.

Philosophy for a 50 USD account: survival first. A trade is only taken if it
can be sized so that hitting its stop costs at most `risk_per_trade` of
equity; if the broker's minimum size makes that impossible the trade is
REFUSED, never "rounded up".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class RiskConfig:
    risk_per_trade: float = 0.01        # fraction of equity lost if the stop is hit
    max_positions: int = 4
    max_total_risk: float = 0.04        # sum of open initial risks (fraction of equity)
    max_currency_risk: float = 0.02     # |net risk| on any single currency
    max_leverage: float = 10.0          # gross notional / equity
    margin_utilization_max: float = 0.5 # used margin / equity
    dd_reduce_start: float = 0.10       # drawdown from peak where risk starts to shrink
    dd_reduce_floor: float = 0.35       # risk multiplier reached at dd_halt
    dd_halt: float = 0.25               # kill switch: no new trades past this drawdown
    daily_loss_limit: float = 0.03      # no new trades for the rest of the UTC day
    min_units: int = 1                  # broker minimum (OANDA: 1 unit; MT4 0.01 lot = 1000)
    unit_step: int = 1


@dataclass
class OpenRisk:
    symbol: str
    base: str
    quote: str
    direction: int
    risk_frac: float      # initial risk as fraction of equity at entry
    notional_usd: float
    margin_rate: float


@dataclass
class RiskState:
    peak_equity: float
    day: object = None
    day_start_equity: float = 0.0
    halted: bool = False
    halt_reason: str = ""
    events: list = field(default_factory=list)


class RiskManager:
    def __init__(self, cfg: RiskConfig, initial_equity: float):
        self.cfg = cfg
        self.state = RiskState(peak_equity=initial_equity, day_start_equity=initial_equity)

    # ----------------------------------------------------------------- equity
    def on_equity(self, ts, equity: float) -> None:
        st = self.state
        if equity > st.peak_equity:
            st.peak_equity = equity
        day = ts.date() if hasattr(ts, "date") else ts
        if st.day != day:
            st.day = day
            st.day_start_equity = equity
        dd = 1 - equity / st.peak_equity
        if not st.halted and dd >= self.cfg.dd_halt:
            st.halted = True
            st.halt_reason = f"drawdown {dd:.1%} >= {self.cfg.dd_halt:.0%}"
            st.events.append((ts, "HALT", st.halt_reason))

    def drawdown(self, equity: float) -> float:
        return max(0.0, 1 - equity / self.state.peak_equity)

    def risk_multiplier(self, equity: float) -> float:
        """Shrink risk linearly as drawdown deepens (anti-martingale)."""
        c = self.cfg
        dd = self.drawdown(equity)
        if dd <= c.dd_reduce_start:
            return 1.0
        if dd >= c.dd_halt:
            return 0.0
        x = (dd - c.dd_reduce_start) / (c.dd_halt - c.dd_reduce_start)
        return 1.0 - x * (1.0 - c.dd_reduce_floor)

    # ----------------------------------------------------------------- sizing
    def size(
        self,
        *,
        equity: float,
        symbol: str,
        base: str,
        quote: str,
        direction: int,
        price: float,
        stop_dist: float,
        quote_usd: float,
        margin_rate: float,
        open_positions: list[OpenRisk],
    ) -> tuple[int, str]:
        """Return (units, reason). units == 0 means the trade is refused."""
        c, st = self.cfg, self.state
        if st.halted:
            return 0, "halted: " + st.halt_reason
        if equity <= 0 or not math.isfinite(stop_dist) or stop_dist <= 0 or price <= 0:
            return 0, "invalid inputs"
        if st.day_start_equity > 0 and equity < st.day_start_equity * (1 - c.daily_loss_limit):
            return 0, "daily loss limit"
        if len(open_positions) >= c.max_positions:
            return 0, "max positions"
        mult = self.risk_multiplier(equity)
        risk_frac = c.risk_per_trade * mult
        if risk_frac <= 0:
            return 0, "risk multiplier 0"
        used = sum(p.risk_frac for p in open_positions)
        if used + risk_frac > c.max_total_risk + 1e-12:
            risk_frac = c.max_total_risk - used
            if risk_frac < 0.25 * c.risk_per_trade:
                return 0, "portfolio risk budget"
        # currency concentration (long EURUSD = +EUR, -USD)
        exp: dict[str, float] = {}
        for p in open_positions:
            exp[p.base] = exp.get(p.base, 0) + p.direction * p.risk_frac
            exp[p.quote] = exp.get(p.quote, 0) - p.direction * p.risk_frac
        for ccy, sign in ((base, direction), (quote, -direction)):
            cur = exp.get(ccy, 0.0)
            room = c.max_currency_risk - sign * cur
            if room < risk_frac:
                risk_frac = room
        if risk_frac < 0.25 * c.risk_per_trade:
            return 0, "currency concentration"

        risk_usd = equity * risk_frac
        loss_per_unit_usd = stop_dist * quote_usd
        units = risk_usd / loss_per_unit_usd
        notional_per_unit = price * quote_usd
        # leverage & margin caps
        gross = sum(p.notional_usd for p in open_positions)
        units = min(units, max(0.0, c.max_leverage * equity - gross) / notional_per_unit)
        used_margin = sum(p.notional_usd * p.margin_rate for p in open_positions)
        free = c.margin_utilization_max * equity - used_margin
        units = min(units, max(0.0, free) / (notional_per_unit * margin_rate))
        units = int(math.floor(units / c.unit_step + 1e-9) * c.unit_step)
        if units < c.min_units:
            return 0, f"below broker minimum ({units} < {c.min_units} units)"
        return units, "ok"
