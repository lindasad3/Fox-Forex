"""Hour-of-day return seasonality scan (Ranaldo 2009 style), dev vs holdout.
Mean H1 log-return by UTC hour in bps, with t-stats, for each pair."""
from __future__ import annotations
import sys
from pathlib import Path
import numpy as np
import pandas as pd
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from foxforex import data  # noqa: E402


def scan(sym, start, end):
    d = data.load(sym, "H1", start, end)
    r = np.log(d.close).diff() * 1e4
    r = r[d.index.to_series().diff() == pd.Timedelta("1h")]  # contiguous hours only
    g = r.groupby(r.index.hour)
    return pd.DataFrame({"mean_bps": g.mean(), "t": g.mean() / (g.std() / np.sqrt(g.count()))})


if __name__ == "__main__":
    for sym in ["EURUSD", "GBPUSD", "USDJPY", "EURGBP"]:
        a = scan(sym, "2009-01-01", "2020-01-01")
        b = scan(sym, "2020-01-01", "2027-01-01")
        j = a.join(b, lsuffix="_dev", rsuffix="_hold").round(2)
        sig = j[(j.t_dev.abs() > 2.5)]
        print(f"== {sym}: hours with |t_dev|>2.5 (and their holdout values)")
        print(sig.to_string())
