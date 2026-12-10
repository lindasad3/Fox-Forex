"""Stage 2 - independent robustness check on a broader, longer universe.

ECB daily reference rates (1999-2026, ~14:15 CET fixing, close only) for 9
USD pairs. Close-only data -> simple vectorised simulation: volatility-scaled
positions, costs on turnover, financing = rate differential (when known)
minus broker mark-up. Purpose: does a strategy FAMILY have an edge across
27 years and 9 pairs, or did it only look good on 4 pairs over 2009-2019?

    python -m research.ecb_robustness /home/user/fx-data/karmane/data.parquet
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from foxforex import rates  # noqa: E402

PAIRS = {  # pair: (base, quote)
    "EURUSD": ("EUR", "USD"), "GBPUSD": ("GBP", "USD"), "AUDUSD": ("AUD", "USD"), "NZDUSD": ("NZD", "USD"),
    "USDJPY": ("USD", "JPY"), "USDCHF": ("USD", "CHF"), "USDCAD": ("USD", "CAD"), "USDNOK": ("USD", "NOK"),
    "USDSEK": ("USD", "SEK"),
}
HALF_SPREAD_BPS = {"EURUSD": 0.6, "GBPUSD": 0.8, "AUDUSD": 0.9, "NZDUSD": 1.3, "USDJPY": 0.7, "USDCHF": 1.0,
                   "USDCAD": 1.0, "USDNOK": 4.0, "USDSEK": 4.0}


def load_ecb(path) -> pd.DataFrame:
    d = pd.read_parquet(path)
    d["date"] = pd.to_datetime(d["date"])
    usd_per = d.pivot(index="date", columns="currency_code", values="usd_per_unit")
    eurusd = d.groupby("date").eur_to_usd.first()
    px = pd.DataFrame(index=usd_per.index)
    px["EURUSD"] = eurusd
    for p, (b, q) in PAIRS.items():
        if p == "EURUSD":
            continue
        if q == "USD":
            px[p] = usd_per[b]
        else:
            px[p] = 1 / usd_per[q]
    return px.dropna(how="all").ffill()


def signal(px: pd.Series, kind: str, lb: int) -> pd.Series:
    if kind == "tsmom":
        return np.sign(px / px.shift(lb) - 1)
    if kind == "ema":
        f = px.ewm(span=max(2, lb // 4), adjust=False).mean()
        s = px.ewm(span=lb, adjust=False).mean()
        return np.sign(f - s)
    if kind == "breakout":  # Donchian state: +1 after new lb-high until new lb/2-low
        hi = px.shift(1).rolling(lb).max()
        lo = px.shift(1).rolling(lb).min()
        xlo = px.shift(1).rolling(max(5, lb // 2)).min()
        xhi = px.shift(1).rolling(max(5, lb // 2)).max()
        st = np.zeros(len(px))
        cur = 0
        for i, (p, h, l, xl, xh) in enumerate(zip(px.values, hi.values, lo.values, xlo.values, xhi.values)):
            if cur == 1 and p < xl:
                cur = 0
            elif cur == -1 and p > xh:
                cur = 0
            if p > h:
                cur = 1
            elif p < l:
                cur = -1
            st[i] = cur
        return pd.Series(st, index=px.index)
    if kind == "meanrev":
        z = (px - px.rolling(lb).mean()) / px.rolling(lb).std()
        return -np.sign(z).where(z.abs() > 1.0, 0)
    raise ValueError(kind)


def rate_diff(px: pd.DataFrame, pair: str) -> pd.Series | None:
    b, q = PAIRS[pair]
    try:
        return pd.Series([rates.rate(b, d.date()) - rates.rate(q, d.date()) for d in px.index], index=px.index)
    except KeyError:
        return None


def simulate(px: pd.DataFrame, kind: str, lb: int, target_vol: float = 0.10, markup: float = 0.02,
             start="2000-06-01", end=None) -> pd.Series:
    if kind.startswith("carry"):
        px = px[[p for p in px.columns if rate_diff(px.iloc[:3], p) is not None]]
    rets = np.log(px).diff()
    vol = rets.rolling(60).std() * np.sqrt(260)
    n = px.shape[1]
    w = pd.DataFrame(index=px.index, columns=px.columns, dtype=float)
    for p in px.columns:
        if kind.startswith("carry"):
            diff = rate_diff(px, p)
            s = np.sign(diff).where(diff.abs() > markup + 0.005, 0)  # only if carry beats the mark-up
            if kind == "carry_trend":
                s = s.where(np.sign(px[p] / px[p].shift(lb) - 1) == s, 0)
        else:
            s = signal(px[p], kind, lb)
        w[p] = s * (target_vol / np.sqrt(n)) / vol[p]  # equal risk per pair, no diversification credit
    w = w.clip(-3, 3).shift(1)  # decided at close t-1, held over day t
    gross = (w * rets).sum(axis=1)
    turnover = w.diff().abs()
    cost = sum(turnover[p] * HALF_SPREAD_BPS[p] / 1e4 for p in px.columns)
    fin = pd.Series(0.0, index=px.index)
    days = px.index.to_series().diff().dt.days.fillna(1).clip(upper=4)
    for p in px.columns:
        diff = rate_diff(px, p)
        if diff is None:
            diff = pd.Series(0.0, index=px.index)  # unknown history: mark-up only
        fin += (w[p] * diff - w[p].abs() * markup) * days / 365
    net = (gross - cost + fin)
    net = net[net.index >= pd.Timestamp(start)]
    if end:
        net = net[net.index < pd.Timestamp(end)]
    return net


def stats(r: pd.Series) -> dict:
    ann = 260
    sh = r.mean() / r.std() * np.sqrt(ann)
    eq = r.cumsum()
    dd = (eq.cummax() - eq).max()
    return {"ann_ret": round(r.mean() * ann, 4), "sharpe": round(sh, 3), "t": round(sh * np.sqrt(len(r) / ann), 2),
            "maxdd_logpts": round(dd, 3)}


def main(path):
    px = load_ecb(path)
    rows = []
    for kind, lbs in {"tsmom": (20, 60, 120, 250), "ema": (50, 100, 200), "breakout": (20, 55, 100),
                      "meanrev": (5, 10, 20), "carry": (0,), "carry_trend": (60, 120, 250)}.items():
        for lb in lbs:
            r = simulate(px, kind, lb)
            row = {"kind": kind, "lb": lb} | stats(r)
            for a, b in (("2000", "2009"), ("2009", "2020"), ("2020", "2027")):
                rr = r[(r.index >= a) & (r.index < b)]
                row[f"sh_{a}-{b[2:]}"] = stats(rr)["sharpe"]
            rows.append(row)
    df = pd.DataFrame(rows)
    print(df.to_string())
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    df.to_csv(out / "ecb_robustness.csv", index=False)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/home/user/fx-data/karmane/data.parquet")
