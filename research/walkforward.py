"""Stage 3 - walk-forward test of the SELECTION PROCESS itself (dev period).

Each year Y in 2013..2019: pick the configuration with the best Sharpe over
the previous `train_years` (D1 configurations only), hold it during Y.
If 'pick the in-sample best' has value, the stitched out-of-sample series
should be positive. Also reports the deflated Sharpe of the best D1 config.
"""
from __future__ import annotations
import sys
from pathlib import Path
import numpy as np
import pandas as pd
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from foxforex import metrics  # noqa: E402


def main(train_years=4):
    df = pd.read_csv(ROOT / "reports/grid_dev.csv")
    R = pd.read_parquet(ROOT / "reports/grid_dev_returns.parquet")
    d1 = [l for l in df.label if "[D1]" in l]
    R = R[d1].fillna(0)
    sr = R.mean() / R.std()
    best = sr.idxmax()
    print(f"D1 trials: {len(d1)}; best in-sample: {best} (ann. Sharpe {sr.max()*np.sqrt(260):.2f})")
    print(f"  Deflated Sharpe (D1 trials only): {metrics.deflated_sharpe(R[best], len(d1), sr.std()):.3f}")
    oos = []
    for y in range(2013, 2020):
        tr = R[(R.index >= f"{y-train_years}-01-01") & (R.index < f"{y}-01-01")]
        te = R[(R.index >= f"{y}-01-01") & (R.index < f"{y+1}-01-01")]
        s = tr.mean() / tr.std()
        pick = s.idxmax()
        # also: median of the top-10 (less noisy than the single best)
        top = s.sort_values(ascending=False).index[:10]
        oos.append(dict(year=y, pick=pick[:70], train_sh=round(s.max() * np.sqrt(260), 2),
                        test_sh=round(te[pick].mean() / te[pick].std() * np.sqrt(260), 2),
                        test_ret=round(te[pick].sum(), 4), top10_test_ret=round(te[top].mean(axis=1).sum(), 4)))
    o = pd.DataFrame(oos)
    pd.set_option("display.width", 250)
    print(o.to_string())
    print(f"Stitched OOS: mean yearly return of single pick {o.test_ret.mean():.4f}, of top-10 basket {o.top10_test_ret.mean():.4f}")
    print(f"Years positive: pick {(o.test_ret > 0).sum()}/{len(o)}, top10 {(o.top10_test_ret > 0).sum()}/{len(o)}")


if __name__ == "__main__":
    main()
