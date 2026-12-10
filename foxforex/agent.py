"""The autonomous agent.

Design: "run once per bar, then exit". Every protective stop lives on the
broker's server (attached on fill), so the agent does not need to be online
between runs: if the machine dies, every position is still protected. A
scheduler (cron, systemd timer, GitHub Actions) calls `run_once` every hour;
the agent only acts when a new bar of its timeframe has closed.

Safety layers, in order:
  1. mode: 'paper' (simulated) / 'practice' (OANDA demo) / 'live'.
  2. live mode requires the environment variable FOXFOREX_LIVE_CONFIRM=yes
     AND the EDGE GATE to be open (forward evidence), unless the operator
     explicitly sets allow_unproven_edge (logged loudly every run).
  3. KILL file -> no new trades (optionally flatten everything).
  4. RiskManager: per-trade risk, portfolio heat, currency concentration,
     margin/leverage caps, daily loss limit, drawdown brake and kill switch.
  5. Absolute floor: equity below initial_capital * (1 - dd_halt) halts the
     agent even if its state file was lost.
  6. Spread guard: no entry while the live spread is abnormally wide.
"""
from __future__ import annotations

import json
import logging
import math
import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import instruments as instr
from . import strategies as S
from .broker.base import Broker, BrokerTrade, OrderRejected
from .risk import OpenRisk, RiskConfig, RiskManager

log = logging.getLogger("foxforex.agent")
BAR = {"H1": pd.Timedelta("1h"), "H4": pd.Timedelta("4h"), "D1": pd.Timedelta("24h")}


@dataclass
class AgentConfig:
    mode: str = "paper"                         # paper | practice | live
    broker: str = "oanda"                       # oanda | mt5
    mt5: dict = field(default_factory=dict)     # MT5 options (symbol_map, magic, server_utc_offset...)
    symbols: list = field(default_factory=lambda: ["EURUSD", "GBPUSD", "USDJPY", "EURGBP"])
    strategy: dict = field(default_factory=lambda: {"kind": "MeanReversion", "params": {
        "timeframe": "D1", "n": 20, "z_entry": 2.0, "adx_max": 25.0, "stop_atr": 1.5, "max_hold": 5}})
    risk: RiskConfig = field(default_factory=RiskConfig)
    initial_capital: float = 50.0
    state_path: str = "state/agent_state.json"
    journal_path: str = "state/journal.jsonl"
    kill_file: str = "state/KILL"
    flatten_on_halt: bool = False
    max_spread_mult: float = 3.0
    pending_ttl_hours: int = 6
    tag: str = "foxforex"
    # edge gate (live mode only)
    gate_state_path: str = "state/practice_state.json"
    gate_min_trades: int = 60
    gate_max_pvalue: float = 0.10
    gate_max_dd: float = 0.15
    allow_unproven_edge: bool = False

    @classmethod
    def load(cls, path: str | Path) -> "AgentConfig":
        raw = tomllib.loads(Path(path).read_text())
        risk = RiskConfig(**raw.pop("risk", {}))
        return cls(risk=risk, **raw)

    def build_strategy(self) -> S.Strategy:
        return S.build(self.strategy["kind"], **self.strategy.get("params", {}))


# --------------------------------------------------------------------- state
def load_state(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {"peak_equity": None, "halted": False, "halt_reason": "", "day": None, "day_start_equity": None,
            "last_bar": {}, "pending": {}, "trades": {}, "forward": []}


def save_state(path: Path, st: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str))
    tmp.replace(path)  # atomic


def journal(cfg: AgentConfig, event: str, **kw) -> None:
    p = Path(cfg.journal_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": pd.Timestamp.now(tz="UTC").isoformat(), "mode": cfg.mode, "event": event} | kw
    with p.open("a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    log.info("%s %s", event, json.dumps(kw, default=str)[:400])


# --------------------------------------------------------------------- edge gate
def edge_gate(forward: list[dict], min_trades: int, max_p: float, max_dd: float) -> tuple[bool, dict]:
    """Forward (paper/practice) evidence that the edge is real.
    One-sided t-test on trade R-multiples + drawdown cap."""
    from scipy import stats as sst

    R = np.array([f["r"] for f in forward if f.get("r") is not None and math.isfinite(f["r"])], float)
    info = {"trades": int(len(R))}
    if len(R) < min_trades:
        return False, info | {"reason": f"need {min_trades} forward trades, have {len(R)}"}
    t, p2 = sst.ttest_1samp(R, 0.0)
    p = p2 / 2 if t > 0 else 1 - p2 / 2
    eq = np.cumprod(1 + 0.01 * R)
    dd = float((1 - eq / np.maximum.accumulate(eq)).max())
    info |= {"mean_R": round(float(R.mean()), 3), "p_value": round(float(p), 4), "max_dd_at_1pct": round(dd, 3)}
    ok = p <= max_p and R.mean() > 0 and dd <= max_dd
    return ok, info | {"reason": "open" if ok else "insufficient evidence"}


# --------------------------------------------------------------------- helpers
def _conv_prices(broker: Broker, symbols: list[str]) -> dict[str, float]:
    need = set(symbols)
    for s in symbols:
        cs = instr.conversion_symbol(instr.get(s))
        if cs:
            need.add(cs)
    q = broker.quotes(sorted(need))
    return {s: (b + a) / 2 for s, (b, a) in q.items()}


def _bar_start(ts: pd.Timestamp, tf: str) -> pd.Timestamp:
    if tf == "D1":
        x = ts - pd.Timedelta(hours=20)
        return x.normalize() + pd.Timedelta(hours=20)
    if tf == "H4":
        return ts.floor("4h")
    return ts.floor("1h")


def weekend_window(now: pd.Timestamp) -> bool:
    """Friday 20:00 UTC -> Sunday 21:00 UTC. A bar that closes on Friday 20:00
    is acted upon at the Sunday re-open, exactly like the backtester (which
    executes at the next bar's open). Acting on Friday evening would enter
    positions right before the weekend gap with thin liquidity."""
    d, h = now.dayofweek, now.hour
    return (d == 4 and h >= 20) or d == 5 or (d == 6 and h < 21)


def _meta(t: BrokerTrade) -> dict:
    try:
        return json.loads(t.comment) if t.comment else {}
    except json.JSONDecodeError:
        return {}


# --------------------------------------------------------------------- main step
def run_once(broker: Broker, cfg: AgentConfig, now: pd.Timestamp | None = None) -> dict:
    now = now or pd.Timestamp.now(tz="UTC")
    strat = cfg.build_strategy()
    tf = strat.timeframe
    sp = Path(cfg.state_path)
    st = load_state(sp)
    summary = {"now": str(now), "mode": cfg.mode, "actions": []}

    # ---- account & risk state
    acct = broker.account()
    equity = acct.nav
    rm = RiskManager(cfg.risk, cfg.initial_capital)
    rm.state.peak_equity = max(st["peak_equity"] or cfg.initial_capital, cfg.initial_capital)
    rm.state.halted = st["halted"]
    rm.state.halt_reason = st["halt_reason"]
    if st["day"]:
        rm.state.day = pd.Timestamp(st["day"]).date()
        rm.state.day_start_equity = st["day_start_equity"]
    rm.on_equity(now, equity)
    if equity < cfg.initial_capital * (1 - cfg.risk.dd_halt) and not rm.state.halted:
        rm.state.halted, rm.state.halt_reason = True, f"equity {equity:.2f} below absolute floor"
    manual_kill = Path(cfg.kill_file).exists()
    if rm.state.events:
        journal(cfg, "HALT", reason=rm.state.halt_reason, equity=equity)
    summary.update(equity=round(equity, 2), peak=round(rm.state.peak_equity, 2), halted=rm.state.halted,
                   kill_file=manual_kill)

    # ---- live-mode gates
    entries_allowed = not rm.state.halted and not manual_kill
    if cfg.mode == "live":
        if os.environ.get("FOXFOREX_LIVE_CONFIRM") != "yes":
            raise SystemExit("live mode refused: set FOXFOREX_LIVE_CONFIRM=yes to trade real money")
        gp = Path(cfg.gate_state_path)
        fwd = load_state(gp)["forward"] if gp.exists() else []
        ok, info = edge_gate(fwd, cfg.gate_min_trades, cfg.gate_max_pvalue, cfg.gate_max_dd)
        summary["edge_gate"] = info | {"open": ok}
        if not ok:
            if cfg.allow_unproven_edge:
                journal(cfg, "WARNING_UNPROVEN_EDGE", gate=info,
                        msg="operator override: trading real money WITHOUT statistical evidence of an edge")
            else:
                entries_allowed = False
                journal(cfg, "EDGE_GATE_CLOSED", gate=info)

    # ---- reconcile trades
    trades = broker.open_trades()
    ours = {t.trade_id: t for t in trades if t.tag == cfg.tag}
    foreign = [t for t in trades if t.tag != cfg.tag]
    for tid in list(st["trades"]):
        if tid not in ours:  # closed by its server-side stop (or manually)
            meta = st["trades"].pop(tid)
            try:
                exit_px = broker.exit_price(tid)
            except Exception:  # informational only
                exit_px = None
            exit_px = exit_px if exit_px is not None else meta.get("last_stop")
            r = None
            if exit_px is not None and meta.get("risk_dist"):
                r = meta["dir"] * (exit_px - meta["entry"]) / meta["risk_dist"]
            st["forward"].append({"symbol": meta["symbol"], "closed": str(now), "r": r, "how": "stop/external"})
            journal(cfg, "TRADE_CLOSED_EXTERNALLY", trade_id=tid, symbol=meta["symbol"], approx_r=r)
    if any(t.stop is None for t in foreign):
        entries_allowed = False
        journal(cfg, "FOREIGN_TRADE_WITHOUT_STOP", ids=[t.trade_id for t in foreign if t.stop is None])

    if (rm.state.halted or manual_kill) and cfg.flatten_on_halt:
        for t in ours.values():
            px = broker.close_trade(t.trade_id)
            journal(cfg, "FLATTEN", trade_id=t.trade_id, symbol=t.symbol, price=px)
            st["trades"].pop(t.trade_id, None)
        ours = {}

    mids = _conv_prices(broker, cfg.symbols)
    quotes = broker.quotes(cfg.symbols)

    def q2usd(inst, price):
        return instr.quote_to_usd(inst, price, mids)

    def open_risk() -> list[OpenRisk]:
        out = []
        for t in list(ours.values()) + foreign:
            inst = instr.get(t.symbol)
            px = mids.get(t.symbol, t.entry_price)
            meta = st["trades"].get(t.trade_id) or _meta(t)
            rf = meta.get("risk_frac")
            if rf is None and t.stop is not None:
                rf = abs(t.entry_price - t.stop) * abs(t.units) * q2usd(inst, px) / max(equity, 1e-9)
            out.append(OpenRisk(t.symbol, inst.base, inst.quote, t.direction, rf or cfg.risk.risk_per_trade,
                                abs(t.units) * px * q2usd(inst, px), inst.margin_rate))
        return out

    # ---- per symbol
    for sym in cfg.symbols:
        inst = instr.get(sym)
        try:
            bars = broker.candles(sym, tf, count=strat.warmup() + 60)
        except Exception as exc:  # data outage: never act on missing data
            journal(cfg, "DATA_ERROR", symbol=sym, error=str(exc))
            continue
        if len(bars) < strat.warmup():
            journal(cfg, "NOT_ENOUGH_BARS", symbol=sym, bars=len(bars))
            continue
        last = bars.index[-1]
        pos = next((t for t in ours.values() if t.symbol == sym), None)
        new_bar = st["last_bar"].get(sym) is None or pd.Timestamp(st["last_bar"][sym]) < last
        if new_bar and weekend_window(now):
            continue  # decide at the re-open (see weekend_window)
        if new_bar:
            sig = strat.signals(bars)
            row = sig.iloc[-1]
            order: dict = {}
            if pos is not None:
                meta = st["trades"].setdefault(pos.trade_id, {"symbol": sym, "dir": pos.direction,
                                                              "entry": pos.entry_price} | _meta(pos))
                since = bars[bars.index >= _bar_start(pos.open_time, tf)]
                nbars = len(since)
                if pos.direction > 0:
                    best = max(pos.entry_price, float(since["close"].max())) if nbars else pos.entry_price
                else:
                    best = min(pos.entry_price, float(since["close"].min())) if nbars else pos.entry_price
                td = row["trail_dist"]
                if np.isfinite(td) and pos.stop is not None:
                    cand = best - td if pos.direction > 0 else best + td
                    better = cand > pos.stop if pos.direction > 0 else cand < pos.stop
                    if better:
                        broker.set_stop(pos.trade_id, cand, symbol=sym)
                        journal(cfg, "TRAIL_STOP", trade_id=pos.trade_id, symbol=sym, old=pos.stop, new=cand)
                        pos.stop = cand
                meta["last_stop"] = pos.stop
                e = int(row["entry"])
                mb = int(meta.get("max_bars") or 0)
                if pos.direction > 0 and (row["exit_long"] or e < 0):
                    order["exit"] = "signal"
                elif pos.direction < 0 and (row["exit_short"] or e > 0):
                    order["exit"] = "signal"
                elif mb and nbars >= mb:
                    order["exit"] = "time"
            e = int(row["entry"])
            if e != 0 and (pos is None or ("exit" in order and pos.direction != e)):
                sd = float(row["stop_dist"])
                if np.isfinite(sd) and sd > 0:
                    order.update(enter=e, stop_dist=sd, max_bars=int(row["max_bars"]),
                                 expires=str(now + pd.Timedelta(hours=cfg.pending_ttl_hours)), bar=str(last))
            st["last_bar"][sym] = str(last)
            if "exit" in order and pos is not None:
                bid, ask = quotes[sym]
                px = broker.close_trade(pos.trade_id)
                meta = st["trades"].pop(pos.trade_id, {})
                r = None
                if meta.get("risk_dist"):
                    r = pos.direction * (px - meta["entry"]) / meta["risk_dist"]
                st["forward"].append({"symbol": sym, "closed": str(now), "r": r, "how": order["exit"]})
                journal(cfg, "EXIT", trade_id=pos.trade_id, symbol=sym, reason=order["exit"], price=px, r=r)
                summary["actions"].append(f"exit {sym} ({order['exit']})")
                ours.pop(pos.trade_id, None)
                pos = None
            if "enter" in order:
                st["pending"][sym] = {k: order[k] for k in ("enter", "stop_dist", "max_bars", "expires", "bar")}
            else:
                st["pending"].pop(sym, None)

        # ---- pending entry (new, or postponed because of a wide spread)
        pend = st["pending"].get(sym)
        if pend is None or pos is not None:
            continue
        if pd.Timestamp(pend["expires"]) < now:
            journal(cfg, "PENDING_EXPIRED", symbol=sym)
            st["pending"].pop(sym)
            continue
        if not entries_allowed:
            journal(cfg, "ENTRY_BLOCKED", symbol=sym, halted=rm.state.halted, kill=manual_kill)
            st["pending"].pop(sym)
            continue
        bid, ask = quotes[sym]
        spread = ask - bid
        if spread > cfg.max_spread_mult * inst.spread:
            journal(cfg, "SPREAD_TOO_WIDE", symbol=sym, spread_pips=round(spread / inst.pip, 2))
            continue  # retry next run until expiry
        dirn = int(pend["enter"])
        ref = ask if dirn > 0 else bid
        sd = float(pend["stop_dist"])
        qu = q2usd(inst, ref)
        units, why = rm.size(equity=equity, symbol=sym, base=inst.base, quote=inst.quote, direction=dirn, price=ref,
                             stop_dist=sd + spread / 2 + inst.slippage, quote_usd=qu, margin_rate=inst.margin_rate,
                             open_positions=open_risk())
        if units <= 0:
            journal(cfg, "ENTRY_REFUSED", symbol=sym, reason=why)
            st["pending"].pop(sym)
            continue
        stop = ref - dirn * sd
        risk_frac = (sd + spread / 2 + inst.slippage) * units * qu / equity
        meta = {"symbol": sym, "dir": dirn, "risk_frac": round(risk_frac, 5), "risk_dist": sd, "max_bars": pend["max_bars"]}
        try:
            fill = broker.market_order(sym, dirn * units, stop, tag=cfg.tag,
                                       comment=json.dumps({"risk_frac": meta["risk_frac"], "max_bars": pend["max_bars"],
                                                           "risk_dist": round(sd, 6)}))
        except OrderRejected as exc:
            # e.g. MARKET_HALTED at the Sunday re-open: keep the order pending,
            # it is retried every run until it expires (pending_ttl_hours).
            journal(cfg, "ORDER_REJECTED", symbol=sym, error=str(exc), retry_until=pend["expires"])
            continue
        meta.update(entry=fill.price, last_stop=stop, opened=str(now))
        st["trades"][fill.trade_id] = meta
        st["pending"].pop(sym)
        ours[fill.trade_id] = BrokerTrade(fill.trade_id, sym, fill.units, fill.price, now, stop, tag=cfg.tag)
        journal(cfg, "ENTRY", trade_id=fill.trade_id, symbol=sym, units=fill.units, price=fill.price, stop=stop,
                risk_frac=meta["risk_frac"], equity=equity)
        summary["actions"].append(f"enter {sym} {'long' if dirn > 0 else 'short'} {abs(fill.units)}u")

    # ---- persist
    st["peak_equity"] = rm.state.peak_equity
    st["halted"], st["halt_reason"] = rm.state.halted, rm.state.halt_reason
    st["day"], st["day_start_equity"] = str(rm.state.day), rm.state.day_start_equity
    st["config"] = {"mode": cfg.mode, "strategy": strat.name, "risk": asdict(cfg.risk)}
    save_state(sp, st)
    summary["open_trades"] = len(ours)
    summary["forward_trades"] = len(st["forward"])
    journal(cfg, "RUN", **{k: v for k, v in summary.items() if k != "now"})
    return summary
