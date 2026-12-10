"""Stage 1 - broad search on the DEVELOPMENT period only (2009-2019).

The 2020-2026 holdout is NOT touched here. Every configuration tried is
logged so that the final selection can be deflated for multiple testing.

    python -m research.grid [--quick]
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from foxforex import backtest, data, metrics, strategies as S  # noqa: E402
from foxforex.risk import RiskConfig  # noqa: E402

DEV_START, DEV_END = "2009-01-01", "2020-01-01"
SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "EURGBP"]
# Research measures the RAW edge: the drawdown brakes and kill switch are
# disabled here (they would truncate bad configurations and hide how bad
# they are). The live risk overlay is evaluated separately.
RESEARCH_RISK = RiskConfig(dd_halt=0.99, dd_reduce_start=0.98, daily_loss_limit=0.99)


def configs(quick: bool = False):
    out = []
    for tf in ("D1", "H4"):
        for en, ex, sa, ta in itertools.product((20, 55, 100), (10, 20, 50), (2.0, 3.0), (0.0, 3.0, 5.0)):
            if ex < en:
                out.append(("DonchianTrend", dict(timeframe=tf, entry_n=en, exit_n=ex, stop_atr=sa, trail_atr=ta)))
        for (f, s), sa, ta in itertools.product(((10, 50), (20, 100), (50, 200)), (2.0, 3.0, 4.0), (0.0, 4.0, 6.0)):
            out.append(("EmaTrend", dict(timeframe=tf, fast=f, slow=s, stop_atr=sa, trail_atr=ta)))
        for lb, sa, ta in itertools.product((20, 60, 120, 250), (3.0, 5.0), (0.0, 5.0)):
            out.append(("TSMomentum", dict(timeframe=tf, lookback=lb, stop_atr=sa, trail_atr=ta)))
        for mv, sa, ta in itertools.product((3, 4), (3.0, 5.0), (0.0, 4.0, 6.0)):
            out.append(("Ensemble", dict(timeframe=tf, min_votes=mv, stop_atr=sa, trail_atr=ta)))
        for n, z, am, sa, mh in itertools.product((10, 20, 50), (1.5, 2.0, 2.5), (20.0, 25.0, 100.0), (1.5, 2.5), (5, 10)):
            out.append(("MeanReversion", dict(timeframe=tf, n=n, z_entry=z, adx_max=am, stop_atr=sa, max_hold=mh)))
    for tp, leh, re_ in itertools.product((1.0, 1.5, 2.0, 3.0), (9, 11), (6, 7)):
        out.append(("SessionBreakout", dict(timeframe="H1", tp_r=tp, last_entry_hour=leh, range_end=re_)))
    for n, z, am, sa, mh in itertools.product((20, 50), (2.0, 2.5), (20.0, 100.0), (1.5, 2.5), (6, 12)):
        out.append(("MeanReversion", dict(timeframe="H1", n=n, z_entry=z, adx_max=am, stop_atr=sa, max_hold=mh)))
    if quick:
        out = out[::15]
    return out


_CACHE: dict = {}


def _data(tf):
    if tf not in _CACHE:
        _CACHE[tf] = {s: data.load(s, tf, end=DEV_END) for s in SYMBOLS}
        # GBPUSD needed for EURGBP conversion is in SYMBOLS already
    return _CACHE[tf]


def evaluate(item):
    kind, params = item
    st = S.build(kind, **params)
    d = _data(st.timeframe)
    t0 = time.time()
    res = backtest.run(d, st, RESEARCH_RISK, 50.0, start=DEV_START, end=DEV_END)
    m = metrics.summary(res, st.name)
    m.update(kind=kind, params=json.dumps(params), seconds=round(time.time() - t0, 1))
    # daily returns kept for deflated-Sharpe / correlation analysis
    r = metrics.daily_returns(res.equity)
    m["_returns"] = r
    # per-symbol contribution (is the edge broad or one lucky pair?)
    if len(res.trades):
        by = res.trades.groupby("symbol").pnl_usd.sum().round(2).to_dict()
        m["pnl_by_symbol"] = json.dumps(by)
        m["symbols_positive"] = int(sum(v > 0 for v in by.values()))
    m.pop("refused", None)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    cfgs = configs(args.quick)
    print(f"{len(cfgs)} configurations on {SYMBOLS} {DEV_START}..{DEV_END}", flush=True)
    rows, rets = [], {}
    t0 = time.time()
    with ProcessPoolExecutor(args.workers) as ex:
        for i, m in enumerate(ex.map(evaluate, cfgs, chunksize=2)):
            rets[m["label"]] = m.pop("_returns")
            rows.append(m)
            if (i + 1) % 25 == 0:
                print(f"  {i + 1}/{len(cfgs)}  {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    df.to_csv(out / "grid_dev.csv", index=False)
    pd.DataFrame(rets).to_parquet(out / "grid_dev_returns.parquet")
    cols = ["label", "cagr", "sharpe", "max_dd", "trades", "profit_factor", "avg_R", "R_t_stat", "symbols_positive", "financing_usd", "costs_usd"]
    print(df.sort_values("sharpe", ascending=False)[cols].head(40).to_string())
    print("\nBy family (median / max Sharpe):")
    df["family"] = df["kind"] + "[" + df["params"].map(lambda p: json.loads(p)["timeframe"]) + "]"
    print(df.groupby("family").sharpe.agg(["count", "median", "max", lambda x: (x > 0).mean()]).round(3).to_string())


if __name__ == "__main__":
    main()
