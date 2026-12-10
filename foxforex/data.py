"""Market data: download, cleaning, resampling.

Canonical format everywhere in the project: a DataFrame indexed by the bar
*open* time (tz-aware UTC) with float columns open/high/low/close/volume.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

# Public mirrors on Hugging Face (Dukascopy H1 2008-2026; OANDA M30 2020-2026).
HF_DUKAS = "https://huggingface.co/datasets/Rogendo/forex-dukas-copy/resolve/main/cache/{sym}_1hour_20080101_20260812.parquet"
HF_ECB = "https://huggingface.co/datasets/Karmane/major-currency-fx-rates-1999-2026/resolve/main/data/data.parquet"
HF_OANDA = "https://huggingface.co/datasets/keeprich/oanda-forex-m30-data/resolve/main/raw/oanda_m30/{sym}_m30_2020-01-01_2026-07-31.csv"
DUKAS_SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "EURGBP", "XAUUSD"]
OANDA_SYMBOLS = {"AUDUSD": "aud_usd", "USDCHF": "usd_chf", "EURUSD": "eur_usd", "GBPUSD": "gbp_usd", "USDJPY": "usd_jpy"}

# Known holes in the source data (bars inside are dropped; trading resumes after).
KNOWN_START = {"USDJPY": pd.Timestamp("2010-10-04", tz="UTC")}  # 9-month gap Jan-Oct 2010


def clean(df: pd.DataFrame, symbol: str = "") -> pd.DataFrame:
    """Remove non-trading bars and obvious garbage. Never fills or invents data."""
    df = df.copy()
    df = df[~df.index.duplicated(keep="first")].sort_index()
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    df = df.dropna()
    # Flat zero-volume bars = market closed (weekends / holidays in Dukascopy dumps).
    flat = (df["high"] == df["low"]) & (df["volume"] <= 0)
    df = df[~flat]
    # FX week: Sunday ~21:00 UTC -> Friday ~22:00 UTC. Drop Saturday and early Sunday.
    dow, hour = df.index.dayofweek, df.index.hour
    weekend = (dow == 5) | ((dow == 6) & (hour < 20)) | ((dow == 4) & (hour >= 22))
    df = df[~weekend]
    # OHLC consistency
    bad = (df["high"] < df[["open", "close"]].max(axis=1)) | (df["low"] > df[["open", "close"]].min(axis=1)) | (df["low"] <= 0)
    df = df[~bad]
    if symbol in KNOWN_START:
        df = df[df.index >= KNOWN_START[symbol]]
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Resample H1 bars. Rules: 'H4' (00/04/08/12/16/20 UTC) or 'D1'.

    D1 bars are cut at 20:00 UTC so that a daily decision is taken *before*
    the 21:00-23:00 UTC rollover, when retail spreads explode.
    """
    if rule == "H1":
        return df
    if rule == "H4":
        kw = dict(rule="4h", origin="epoch")
    elif rule == "D1":
        kw = dict(rule="24h", offset="20h")
    else:
        raise ValueError(rule)
    out = df.resample(label="left", closed="left", **kw).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    # UTC hour at which the bar REALLY opens (Sunday D1 bars open at ~21-22h,
    # in the rollover): the backtester prices the opening fill at that hour.
    hours = pd.Series(df.index.hour, index=df.index)
    out["open_hour"] = hours.resample(label="left", closed="left", **kw).first()
    n = df["close"].resample(label="left", closed="left", **kw).count()
    out = out[n >= (2 if rule == "H4" else 8)]  # drop nearly-empty bars
    return out.dropna()


def path_for(symbol: str, tf: str = "H1") -> Path:
    return DATA_DIR / f"{symbol}_{tf}.parquet"


def load(symbol: str, tf: str = "H1", start: str | None = None, end: str | None = None) -> pd.DataFrame:
    p = path_for(symbol, "H1")
    if not p.exists():
        raise FileNotFoundError(f"{p} missing - run `python -m foxforex.cli fetch-data` first")
    df = pd.read_parquet(p)
    df.index = pd.to_datetime(df.index, utc=True)
    df = resample(df, tf)
    if start:
        df = df[df.index >= pd.Timestamp(start, tz="UTC")]
    if end:
        df = df[df.index < pd.Timestamp(end, tz="UTC")]
    return df


def _read_dukas(path: Path) -> pd.DataFrame:
    raw = pd.read_parquet(path)
    raw["timestamp"] = pd.to_datetime(raw["timestamp"], utc=True)
    return raw.set_index("timestamp")


def _read_oanda_m30(path: Path) -> pd.DataFrame:
    raw = pd.read_csv(path)
    raw["time"] = pd.to_datetime(raw["time"], utc=True)
    raw = raw.set_index("time")[["open", "high", "low", "close", "volume"]]
    h1 = raw.resample("1h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    return h1.dropna()


def fetch_all(raw_dir: Path, force: bool = False) -> list[str]:
    """Download raw files into `raw_dir` (kept separate from code) and write
    cleaned H1 parquet files into data/. Returns the list of symbols written."""
    import requests

    raw_dir = Path(raw_dir)
    (raw_dir / "dukas").mkdir(parents=True, exist_ok=True)
    (raw_dir / "oanda").mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(exist_ok=True)

    def dl(url: str, dest: Path) -> None:
        if dest.exists() and not force:
            return
        r = requests.get(url, timeout=300)
        r.raise_for_status()
        dest.write_bytes(r.content)

    written = []
    for sym in DUKAS_SYMBOLS:
        dest = raw_dir / "dukas" / f"{sym}_1hour.parquet"
        dl(HF_DUKAS.format(sym=sym), dest)
        clean(_read_dukas(dest), sym).to_parquet(path_for(sym))
        written.append(sym)
    # Pairs not in the Dukascopy mirror come from the OANDA M30 mirror (2020+).
    for sym in ("AUDUSD", "USDCHF"):
        dest = raw_dir / "oanda" / f"{OANDA_SYMBOLS[sym]}_m30.csv"
        dl(HF_OANDA.format(sym=OANDA_SYMBOLS[sym]), dest)
        clean(_read_oanda_m30(dest), sym).to_parquet(path_for(sym))
        written.append(sym)
    # ECB daily reference rates 1999-2026 (robustness study on 9 G10 pairs).
    (raw_dir / "karmane").mkdir(exist_ok=True)
    dl(HF_ECB, raw_dir / "karmane" / "data.parquet")
    # Independent OANDA copies of the majors, used to cross-check the Dukascopy data.
    for sym in ("EURUSD", "GBPUSD", "USDJPY"):
        dest = raw_dir / "oanda" / f"{OANDA_SYMBOLS[sym]}_m30.csv"
        dl(HF_OANDA.format(sym=OANDA_SYMBOLS[sym]), dest)
        clean(_read_oanda_m30(dest), sym).to_parquet(DATA_DIR / f"{sym}_H1_oanda.parquet")
    return written


def cross_check(symbol: str) -> dict:
    """Compare Dukascopy vs OANDA H1 closes on the overlap (data sanity check)."""
    a = pd.read_parquet(path_for(symbol))["close"]
    b = pd.read_parquet(DATA_DIR / f"{symbol}_H1_oanda.parquet")["close"]
    a.index = pd.to_datetime(a.index, utc=True)
    b.index = pd.to_datetime(b.index, utc=True)
    j = pd.concat([a, b], axis=1, keys=["dukas", "oanda"]).dropna()
    ra, rb = np.log(j).diff().dropna().T.values
    return {
        "overlap_bars": len(j),
        "median_abs_diff_pips": float((j.dukas - j.oanda).abs().median() / (0.01 if "JPY" in symbol else 0.0001)),
        "return_corr_h1": float(np.corrcoef(ra, rb)[0, 1]),
        "daily_return_corr": float(np.log(j.resample("1D").last().dropna()).diff().dropna().corr().iloc[0, 1]),
    }
