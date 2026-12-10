"""Command line: python -m foxforex.cli <command>

  fetch-data   download + clean historical data into data/
  backtest     backtest the configured strategy (or another) on history
  run          one agent step (what the scheduler calls every hour)
  loop         run forever, one step every N minutes (VPS / Docker)
  replay       drive the LIVE agent code through history with a paper broker
  gate         show the edge-gate verdict from the forward record
  status       print the agent state
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

import pandas as pd

from . import agent as agent_mod
from . import backtest, data, metrics
from .risk import RiskConfig


def _broker(cfg: agent_mod.AgentConfig):
    if cfg.broker == "mt5" and cfg.mode in ("practice", "live"):
        from .broker.mt5 import MT5Broker

        o = dict(cfg.mt5)
        login = os.environ.get("MT5_LOGIN") or o.pop("login", None)
        transport = os.environ.get("FOXFOREX_MT5_TRANSPORT") or o.get("transport", "api")
        bridge = None
        if transport == "files":  # FoxBridge.mq5 inside the terminal instead of the Python IPC link
            from .broker.mt5_bridge import FileBridgeMT5

            bridge = FileBridgeMT5(os.environ.get("FOXFOREX_BRIDGE_DIR") or o.get("bridge_dir"))
        return MT5Broker(
            bridge,
            require="real" if cfg.mode == "live" else "demo",
            magic=o.get("magic", 20261210), deviation_points=o.get("deviation_points", 20),
            symbol_map=o.get("symbol_map"), server_utc_offset=o.get("server_utc_offset"),
            login=int(login) if login else None, password=os.environ.get("MT5_PASSWORD"),
            server=os.environ.get("MT5_SERVER") or o.get("server"), path=os.environ.get("MT5_PATH") or o.get("path"),
        )
    if cfg.mode in ("practice", "live"):
        from .broker.oanda import OandaBroker

        token = os.environ.get("OANDA_TOKEN")
        acct = os.environ.get("OANDA_ACCOUNT_ID")
        if not token or not acct:
            raise SystemExit("OANDA_TOKEN and OANDA_ACCOUNT_ID environment variables are required")
        env = "live" if cfg.mode == "live" else "practice"
        return OandaBroker(token, acct, env=env)
    raise SystemExit("mode 'paper' runs through `replay` (historical) - use 'practice' for forward paper trading")


def cmd_fetch(a):
    print(data.fetch_all(Path(a.raw_dir)))


def cmd_backtest(a):
    cfg = agent_mod.AgentConfig.load(a.config)
    st = cfg.build_strategy()
    syms = a.symbols.split(",") if a.symbols else cfg.symbols
    d = {s: data.load(s, st.timeframe) for s in syms}
    fx = {} if "GBPUSD" in d else {"GBPUSD": data.load("GBPUSD", st.timeframe)}
    res = backtest.run(d, st, cfg.risk, a.capital, start=a.start, end=a.end, fx_rates=fx)
    m = metrics.summary(res, st.name)
    print(json.dumps(m, indent=1, default=str))
    print("yearly:", {k.year: v for k, v in metrics.yearly_returns(res.equity).items()})
    if len(res.trades):
        print("monte-carlo:", json.dumps(metrics.bootstrap_trades(res.trades, a.capital, cfg.risk.risk_per_trade)))
        if a.out:
            res.trades.to_csv(a.out, index=False)


def cmd_run(a):
    cfg = agent_mod.AgentConfig.load(a.config)
    print(json.dumps(agent_mod.run_once(_broker(cfg), cfg), default=str))


def cmd_loop(a):
    cfg = agent_mod.AgentConfig.load(a.config)
    broker = _broker(cfg)
    while True:
        try:
            print(json.dumps(agent_mod.run_once(broker, cfg), default=str), flush=True)
        except SystemExit:
            raise
        except Exception as exc:  # keep the loop alive; positions are protected server-side
            agent_mod.journal(cfg, "RUN_ERROR", error=repr(exc))
        time.sleep(a.minutes * 60)


def cmd_replay(a):
    """Parity test: the live agent, fed historical bars through a paper broker."""
    from .broker.paper import HistoricalFeed, PaperBroker

    cfg = agent_mod.AgentConfig.load(a.config)
    st = cfg.build_strategy()
    work = Path(a.workdir)
    work.mkdir(parents=True, exist_ok=True)
    for f in work.glob("*"):
        f.unlink()
    cfg.state_path = str(work / "state.json")
    cfg.journal_path = str(work / "journal.jsonl")
    cfg.kill_file = str(work / "KILL")
    cfg.mode = "paper"
    syms = sorted(set(cfg.symbols) | {"GBPUSD"})
    h1 = {s: pd.read_parquet(data.path_for(s)) for s in syms}
    for s in h1:
        h1[s].index = pd.to_datetime(h1[s].index, utc=True)
    feed = HistoricalFeed(h1)
    broker = PaperBroker(feed, cfg.initial_capital, work / "broker.json")
    ref = feed.bars(cfg.symbols[0], st.timeframe)
    times = ref.index[(ref.index >= pd.Timestamp(a.start, tz="UTC")) & (ref.index < pd.Timestamp(a.end, tz="UTC"))]
    for i, t in enumerate(times):
        while agent_mod.weekend_window(t):  # production runs hourly: first run after the re-open
            t = t + pd.Timedelta(hours=1)
        broker.advance(t)
        agent_mod.run_once(broker, cfg, now=t)
        # production runs hourly: while an entry is postponed (wide spread), retry each hour
        h = t
        while agent_mod.load_state(Path(cfg.state_path))["pending"] and h < t + pd.Timedelta(hours=cfg.pending_ttl_hours):
            h = h + pd.Timedelta(hours=1)
            broker.advance(h)
            agent_mod.run_once(broker, cfg, now=h)
        if i % 100 == 0:
            print(t, "equity", round(broker.account().nav, 2), flush=True)
    broker.advance(times[-1] + pd.Timedelta(hours=1))
    closed = pd.DataFrame(broker.closed)
    print(f"replay: {len(closed)} closed trades, final balance {broker.balance:.2f}")
    if len(closed):
        closed.to_csv(work / "replay_trades.csv", index=False)
    # same period through the research backtester
    d = {s: data.load(s, st.timeframe) for s in cfg.symbols}
    fx = {} if "GBPUSD" in d else {"GBPUSD": data.load("GBPUSD", st.timeframe)}
    res = backtest.run(d, st, cfg.risk, cfg.initial_capital, start=a.start, end=a.end, fx_rates=fx)
    print(f"backtest: {len(res.trades)} trades, final equity {res.equity.iloc[-1]:.2f}")
    res.trades.to_csv(work / "backtest_trades.csv", index=False)
    if len(closed) and len(res.trades):
        # an entry postponed by the spread guard still belongs to the same bar
        r = closed.assign(t=pd.to_datetime(closed.open_time, utc=True).map(lambda x: agent_mod._bar_start(x, st.timeframe)),
                          d=lambda x: x.units.gt(0).map({True: 1, False: -1}))
        k1 = set(zip(r.symbol, r.t, r.d))
        k2 = set(zip(res.trades.symbol, res.trades.entry_time, res.trades.direction))
        both = len(k1 & k2)
        print(f"entry parity: {both} identical entries; replay-only {len(k1 - k2)}, backtest-only {len(k2 - k1)}")
        for k in sorted(k1 ^ k2, key=lambda x: x[1])[:10]:
            print("   mismatch", "replay" if k in k1 else "backtest", k)


def cmd_check(a):
    """Connection diagnostics: account, demo/real, server time, symbols, minimum sizes. No order."""
    cfg = agent_mod.AgentConfig.load(a.config)
    b = _broker(cfg)
    info = b.diagnostics(cfg.symbols) if hasattr(b, "diagnostics") else {"account": vars(b.account())}
    acct = b.account()
    info["equity_usd"] = round(acct.nav, 2)
    info["config_initial_capital"] = cfg.initial_capital
    info["PROBLEMS"] = check_problems(cfg, info, acct.nav)
    info["VERDICT"] = "OK - pret pour `run`" if not info["PROBLEMS"] else "A CORRIGER avant `run`"
    print(json.dumps(info, indent=1, default=str))


def check_problems(cfg, info: dict, equity_usd: float, now: pd.Timestamp | None = None) -> list[str]:
    """Plain-language list of what would stop the agent from working correctly."""
    now = now or pd.Timestamp.now(tz="UTC")
    out = []
    syms = info.get("symbols", {})
    for s, v in syms.items():
        if isinstance(v, dict) and "error" in v:
            out.append(f"{s}: {v['error']}")
    mins = [v.get("min_units") for v in syms.values() if isinstance(v, dict) and v.get("min_units")]
    if mins and max(mins) > cfg.risk.min_units:
        out.append(f"minimum courtier {max(mins)} unites > risk.min_units {cfg.risk.min_units} dans la config")
    if cfg.initial_capital > 0 and abs(equity_usd / cfg.initial_capital - 1) > 0.10:
        out.append(f"capital du compte {equity_usd:,.0f} USD != initial_capital {cfg.initial_capital:,.0f} de la config: "
                   f"mettez initial_capital = {equity_usd:.0f} (sinon plancher de securite et drawdown faux)")
    if "d1_bars_available" in info:
        need = cfg.build_strategy().warmup() + 60
        if info["d1_bars_available"] < need:
            out.append(f"historique insuffisant: {info['d1_bars_available']} bougies D1 < {need} - ouvrez un graphique "
                       f"H1 de {cfg.symbols[0]} dans MT5, faites defiler vers la gauche, relancez `check`")
        last = info.get("last_complete_D1_bar_utc")
        try:
            if last and now - pd.Timestamp(last) > pd.Timedelta(days=5):
                out.append(f"derniere bougie D1 trop ancienne ({last}): terminal deconnecte ou historique pas a jour")
        except ValueError:
            pass
    term = info.get("terminal") or {}
    if term.get("connected") is False:
        out.append("terminal MT5 non connecte au serveur du courtier")
    return out


def cmd_gate(a):
    cfg = agent_mod.AgentConfig.load(a.config)
    p = Path(a.state or cfg.gate_state_path)
    fwd = agent_mod.load_state(p)["forward"] if p.exists() else []
    ok, info = agent_mod.edge_gate(fwd, cfg.gate_min_trades, cfg.gate_max_pvalue, cfg.gate_max_dd)
    print(json.dumps(info | {"open": ok}, indent=1))


def cmd_status(a):
    cfg = agent_mod.AgentConfig.load(a.config)
    p = Path(cfg.state_path)
    print(p.read_text() if p.exists() else "no state yet")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(prog="foxforex")
    ap.add_argument("--config", default="config/agent.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("fetch-data"); p.add_argument("--raw-dir", default="raw_data"); p.set_defaults(fn=cmd_fetch)
    p = sub.add_parser("backtest")
    p.add_argument("--start", default="2009-01-01"); p.add_argument("--end", default=None)
    p.add_argument("--symbols", default=None); p.add_argument("--capital", type=float, default=50.0)
    p.add_argument("--out", default=None); p.set_defaults(fn=cmd_backtest)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    p = sub.add_parser("loop"); p.add_argument("--minutes", type=float, default=60); p.set_defaults(fn=cmd_loop)
    p = sub.add_parser("replay")
    p.add_argument("--start", default="2024-01-01"); p.add_argument("--end", default="2026-08-01")
    p.add_argument("--workdir", default="state/replay"); p.set_defaults(fn=cmd_replay)
    p = sub.add_parser("gate"); p.add_argument("--state", default=None); p.set_defaults(fn=cmd_gate)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
