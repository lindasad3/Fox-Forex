"""Stage 5 - machine learning, under a strict protocol.

Question: can a model learn, from causal features, the sign of the next
5-day return of FX majors well enough to pay retail costs?

Protocol (fixed before the first run):
  * D1 bars, pairs EURUSD GBPUSD USDJPY EURGBP (+ AUDUSD USDCHF from 2020).
  * Expanding-window walk-forward: train on [2009, Y) minus a 10-day purge,
    predict year Y, for Y = 2013..2026. The model never sees its test year.
  * Models: L2 logistic regression and a shallow gradient-boosting model.
  * Trading rule: vol-scaled position = sign(p - 0.5) if |p - 0.5| > 0.03,
    rebalanced daily with 1/5 of capital per daily signal (overlapping 5-day
    holds), costs = half-spread on turnover + financing (rate diff - mark-up).
  * Success criterion: OOS AUC > 0.52 with permutation p < 0.05 AND positive
    net Sharpe in BOTH 2013-2019 and 2020-2026. Otherwise: rejected.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from foxforex import data, indicators as ind, instruments as instr, rates  # noqa: E402

PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "EURGBP", "AUDUSD", "USDCHF"]
H = 5


def features(sym: str, df: pd.DataFrame, usd_factor: pd.Series, gold: pd.Series) -> pd.DataFrame:
    c = df["close"]
    lr = np.log(c).diff()
    vol20 = lr.rolling(20).std()
    f = pd.DataFrame(index=df.index)
    for n in (1, 2, 5, 10, 20, 60, 120, 250):
        f[f"ret{n}"] = np.log(c / c.shift(n)) / (vol20 * np.sqrt(n))
    f["volratio"] = vol20 / lr.rolling(120).std()
    f["z20"] = ind.zscore(c, 20)
    f["z50"] = ind.zscore(c, 50)
    f["rsi"] = ind.rsi(c, 14) / 100
    f["adx"] = ind.adx(df, 14) / 100
    f["er20"] = ind.efficiency_ratio(c, 20)
    a = ind.atr(df, 20)
    f["dist_hi55"] = (c - df["high"].rolling(55).max()) / a
    f["dist_lo55"] = (c - df["low"].rolling(55).min()) / a
    f["dist_hi250"] = (c - df["high"].rolling(250).max()) / a
    f["dow"] = df.index.dayofweek
    f["month"] = df.index.month
    inst = instr.get(sym)
    diff = pd.Series([rates.rate(inst.base, t.date()) - rates.rate(inst.quote, t.date()) for t in df.index], index=df.index)
    f["carry"] = diff
    f["carry_chg60"] = diff - diff.shift(60)
    f["carry_chg250"] = diff - diff.shift(250)
    sgn = 1 if inst.quote == "USD" else (-1 if inst.base == "USD" else 0)
    f["usd5"] = sgn * usd_factor.reindex(df.index).rolling(5).sum()
    f["usd20"] = sgn * usd_factor.reindex(df.index).rolling(20).sum()
    g = np.log(gold.reindex(df.index).ffill())
    f["gold5"] = g.diff(5)
    f["gold20"] = g.diff(20)
    fwd = np.log(c.shift(-H) / c)
    f["y"] = (fwd > 0).astype(float).where(fwd.notna())
    f["fwd1"] = lr.shift(-1)  # next-day return, for the P&L simulation
    f["vol20"] = vol20
    f["sym"] = sym
    f["half_spread_rel"] = 0.5 * inst.spread / c
    f["diff"] = diff
    return f


def build() -> pd.DataFrame:
    d = {s: data.load(s, "D1") for s in PAIRS}
    gold = data.load("XAUUSD", "D1")["close"]
    # USD factor: average of (USD-quote pairs) returns, sign = USD weakness
    usd_rets = []
    for s in ("EURUSD", "GBPUSD"):
        usd_rets.append(np.log(d[s]["close"]).diff())
    usd_rets.append(-np.log(d["USDJPY"]["close"]).diff())
    usd_factor = pd.concat(usd_rets, axis=1).mean(axis=1)
    frames = [features(s, d[s], usd_factor, gold) for s in PAIRS]
    X = pd.concat(frames).sort_index()
    return X[X.index >= "2009-01-01"]


def walk_forward(X: pd.DataFrame, model_name: str) -> pd.DataFrame:
    feats = [c for c in X.columns if c not in ("y", "fwd1", "vol20", "sym", "half_spread_rel", "diff")]
    out = []
    for Y in range(2013, 2027):
        t0 = pd.Timestamp(f"{Y}-01-01", tz="UTC")
        tr = X[(X.index < t0 - pd.Timedelta(days=2 * H))].dropna(subset=feats + ["y"])
        te = X[(X.index >= t0) & (X.index < pd.Timestamp(f"{Y + 1}-01-01", tz="UTC"))].dropna(subset=feats)
        if len(te) == 0:
            continue
        if model_name == "logit":
            m = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500))
        else:
            m = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
                                               min_samples_leaf=200, random_state=0)
        m.fit(tr[feats], tr["y"])
        te = te.copy()
        te["p"] = m.predict_proba(te[feats])[:, 1]
        out.append(te)
    return pd.concat(out)


def simulate(P: pd.DataFrame, thr=0.03, target_vol=0.10, markup=rates.DEFAULT_MARKUP) -> pd.Series:
    rets = []
    n_pairs = P["sym"].nunique()
    for sym, g in P.groupby("sym"):
        g = g.sort_index()
        sig = np.sign(g["p"] - 0.5).where((g["p"] - 0.5).abs() > thr, 0)
        sig = sig.rolling(H, min_periods=1).mean()  # overlapping 5-day holds
        w = sig * (target_vol / np.sqrt(n_pairs)) / (g["vol20"] * np.sqrt(260))
        w = w.clip(-3, 3)
        gross = w * g["fwd1"]
        cost = w.diff().abs().fillna(w.abs()) * g["half_spread_rel"] * 1.3  # + slippage
        fin = (w * g["diff"] - w.abs() * markup) / 260
        rets.append((gross - cost + fin).rename(sym))
    r = pd.concat(rets, axis=1).fillna(0).sum(axis=1)
    return r


def perm_pvalue(y, p, n=500, seed=0):
    rng = np.random.default_rng(seed)
    auc = roc_auc_score(y, p)
    null = [roc_auc_score(rng.permutation(y), p) for _ in range(n)]
    return auc, float((np.array(null) >= auc).mean())


def main():
    X = build()
    for model in ("logit", "gbm"):
        P = walk_forward(X, model)
        ev = P.dropna(subset=["y"])
        auc, pv = perm_pvalue(ev["y"].to_numpy(), ev["p"].to_numpy())
        r = simulate(P)
        res = {"model": model, "oos_rows": len(ev), "auc": round(auc, 4), "perm_p": pv,
               "acc": round(((ev.p > 0.5) == (ev.y > 0.5)).mean(), 4)}
        for a, b in (("2013", "2020"), ("2020", "2027")):
            rr = r[(r.index >= pd.Timestamp(a, tz="UTC")) & (r.index < pd.Timestamp(b, tz="UTC"))]
            res[f"net_sharpe_{a}-{b[2:]}"] = round(rr.mean() / rr.std() * np.sqrt(260), 3)
            res[f"net_ann_ret_{a}-{b[2:]}"] = round(rr.mean() * 260, 4)
        yearly_auc = ev.groupby(ev.index.year).apply(lambda g: roc_auc_score(g.y, g.p) if g.y.nunique() > 1 else np.nan)
        res["yearly_auc"] = yearly_auc.round(3).to_dict()
        ok = auc > 0.52 and pv < 0.05 and res["net_sharpe_2013-20"] > 0 and res["net_sharpe_2020-27"] > 0
        res["VERDICT"] = "ACCEPTED" if ok else "REJECTED"
        print(res, flush=True)


if __name__ == "__main__":
    main()
