"""Stage 4 - ONE-SHOT holdout test of the candidates frozen after stages 1-3.

Candidates were fixed BEFORE this script was first run (see docs/RESEARCH.md).
Holdout: 2020-01-01 -> 2026-08-12, on the 4 research pairs AND on 2 pairs never
used in research (AUDUSD, USDCHF; OANDA data).
"""
from __future__ import annotations
import json
import sys
from pathlib import Path
import pandas as pd
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from foxforex import backtest, data, metrics, strategies as S  # noqa: E402
from foxforex.risk import RiskConfig  # noqa: E402

CANDIDATES = {
    "MR_D1": S.MeanReversion(n=20, z_entry=2.0, adx_max=25.0, stop_atr=1.5, max_hold=5),
    "TREND_D1": S.EmaTrend(fast=50, slow=200, stop_atr=2.0, trail_atr=4.0),
}
RAW = RiskConfig(dd_halt=0.99, dd_reduce_start=0.98, daily_loss_limit=0.99)
H_START, H_END = "2020-01-01", "2026-08-13"


def main():
    rows = []
    for universe in (["EURUSD", "GBPUSD", "USDJPY", "EURGBP"], ["AUDUSD", "USDCHF"]):
        d = {s: data.load(s, "D1") for s in universe}
        fx = {} if "GBPUSD" in d else {"GBPUSD": data.load("GBPUSD", "D1")}
        for name, st in CANDIDATES.items():
            for label, risk in (("raw", RAW), ("live-risk", RiskConfig())):
                res = backtest.run(d, st, risk, 50.0, start=H_START, end=H_END, fx_rates=fx)
                m = metrics.summary(res, f"{name} {'+'.join(universe)} [{label}]")
                if len(res.trades):
                    m["pnl_by_symbol"] = json.dumps(res.trades.groupby("symbol").pnl_usd.sum().round(2).to_dict())
                rows.append(m)
                if label == "raw":
                    print(m["label"], "yearly:", metrics.yearly_returns(res.equity).to_dict())
    df = pd.DataFrame(rows)
    pd.set_option("display.width", 250)
    cols = ["label", "final_equity", "cagr", "sharpe", "t_stat", "max_dd", "trades", "win_rate", "profit_factor", "avg_R", "pnl_by_symbol"]
    print(df[cols].to_string())
    df.to_csv(ROOT / "reports/holdout.csv", index=False)


if __name__ == "__main__":
    main()
