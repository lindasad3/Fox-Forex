import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from foxforex import agent as A
from foxforex.broker.base import OrderRejected
from foxforex.broker.oanda import OandaBroker, price_str
from foxforex.broker.paper import HistoricalFeed, PaperBroker
from foxforex.risk import RiskConfig


# ------------------------------------------------------------------ OANDA adapter (mocked HTTP)
class FakeResp:
    def __init__(self, code, js):
        self.status_code, self._js, self.text = code, js, json.dumps(js)

    def json(self):
        return self._js


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url, kw))
        for (m, frag), resp in self.routes.items():
            if m == method and frag in url:
                return resp(kw) if callable(resp) else resp
        return FakeResp(404, {"errorMessage": "no route"})


def test_oanda_market_order_attaches_server_side_stop():
    fill = {"orderFillTransaction": {"price": "1.10012", "tradeOpened": {"tradeID": "42", "units": "37"}}}
    s = FakeSession({("POST", "/orders"): FakeResp(201, fill)})
    b = OandaBroker("tok", "001-001-1-001", session=s)
    f = b.market_order("EURUSD", 37, 1.0951234, tag="foxforex", comment="{}")
    assert f.trade_id == "42" and f.units == 37 and f.price == pytest.approx(1.10012)
    body = s.calls[0][2]["json"]["order"]
    assert body["instrument"] == "EUR_USD" and body["units"] == "37" and body["type"] == "MARKET"
    assert body["stopLossOnFill"]["price"] == "1.09512"  # 5 decimals for EURUSD
    assert body["timeInForce"] == "FOK"
    assert s.calls[0][1].startswith("https://api-fxpractice.oanda.com/v3/accounts/001-001-1-001/orders")


def test_oanda_rejected_order_raises():
    cancel = {"orderCancelTransaction": {"reason": "INSUFFICIENT_MARGIN"}}
    s = FakeSession({("POST", "/orders"): FakeResp(201, cancel)})
    b = OandaBroker("tok", "x", session=s)
    with pytest.raises(OrderRejected, match="INSUFFICIENT_MARGIN"):
        b.market_order("USDJPY", -10, 160.5, tag="foxforex", comment="")


def test_oanda_candles_rebuilt_from_h1_like_research():
    from foxforex.data import clean, resample
    idx = pd.date_range("2026-01-04 21:00", "2026-01-10 00:00", freq="1h", tz="UTC")  # Sun evening -> Fri close
    idx = idx[~((idx.dayofweek == 4) & (idx.hour >= 22)) & (idx.dayofweek != 5)]
    rng = np.random.default_rng(1)
    c = 1.1 + np.cumsum(rng.normal(0, 0.0005, len(idx)))
    cs = [{"time": t.isoformat(), "complete": True, "volume": 5,
           "mid": {"o": f"{x:.5f}", "h": f"{x + 0.0004:.5f}", "l": f"{x - 0.0004:.5f}", "c": f"{x + 0.0001:.5f}"}}
          for t, x in zip(idx, c)]
    cs[-1]["complete"] = False  # forming candle must be ignored
    s = FakeSession({("GET", "/candles"): FakeResp(200, {"candles": cs})})
    b = OandaBroker("tok", "x", session=s)
    df = b.candles("EURUSD", "D1", 10)
    assert s.calls[0][2]["params"]["granularity"] == "H1"
    h1 = pd.DataFrame([(pd.Timestamp(x["time"]), float(x["mid"]["o"]), float(x["mid"]["h"]), float(x["mid"]["l"]),
                        float(x["mid"]["c"]), 5.0) for x in cs[:-1]],
                      columns=["t", "open", "high", "low", "close", "volume"]).set_index("t")
    ref = resample(clean(h1, "EURUSD"), "D1")
    pd.testing.assert_frame_equal(df, ref.loc[df.index], check_freq=False, check_names=False)
    # no 2-hour Friday-evening stub bar, only full trading days
    assert all(df.index.dayofweek != 4)


def test_weekend_window():
    assert A.weekend_window(pd.Timestamp("2026-01-09 20:05", tz="UTC"))      # Friday after the D1 close
    assert A.weekend_window(pd.Timestamp("2026-01-10 12:00", tz="UTC"))      # Saturday
    assert not A.weekend_window(pd.Timestamp("2026-01-11 21:05", tz="UTC"))  # Sunday re-open
    assert not A.weekend_window(pd.Timestamp("2026-01-08 20:05", tz="UTC"))  # Thursday


def test_price_precision():
    assert price_str("USDJPY", 150.123456) == "150.123"
    assert price_str("EURGBP", 0.8512345) == "0.85123"


def test_oanda_retries_then_fails_cleanly(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    s = FakeSession({("GET", "/summary"): FakeResp(503, {"x": 1})})
    b = OandaBroker("tok", "x", session=s, retries=2)
    with pytest.raises(RuntimeError, match="failed after 2"):
        b.account()
    assert len(s.calls) == 2


# ------------------------------------------------------------------ agent safety
def _h1(n_days=420, seed=5):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=24 * n_days, freq="1h", tz="UTC")
    idx = idx[(idx.dayofweek < 5)]
    c = 1.1 * np.exp(np.cumsum(rng.normal(0, 0.0012, len(idx))))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.0005, "low": np.minimum(o, c) * 0.9995,
                         "close": c, "volume": 1.0}, index=idx)


def _cfg(tmp_path, **kw):
    cfg = A.AgentConfig(mode="paper", symbols=["EURUSD", "GBPUSD"], state_path=str(tmp_path / "s.json"),
                        journal_path=str(tmp_path / "j.jsonl"), kill_file=str(tmp_path / "KILL"),
                        strategy={"kind": "MeanReversion", "params": {"timeframe": "D1", "n": 10, "z_entry": 1.0,
                                                                      "adx_max": 100.0, "stop_atr": 1.5, "max_hold": 3}})
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def _run_days(cfg, broker, feed, days):
    times = feed.bars("EURUSD", "D1").index[-days:]
    out = []
    for t in times:
        broker.advance(t)
        out.append(A.run_once(broker, cfg, now=t))
    return out


def test_agent_trades_with_stops_and_respects_risk(tmp_path):
    feed = HistoricalFeed({"EURUSD": _h1(), "GBPUSD": _h1(seed=9)})
    broker = PaperBroker(feed, 50.0)
    cfg = _cfg(tmp_path)
    _run_days(cfg, broker, feed, 120)
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    entries = [e for e in j if e["event"] == "ENTRY"]
    assert entries, "the agent should have traded on this noisy series"
    for e in entries:
        assert e["stop"] is not None
        assert e["risk_frac"] <= cfg.risk.risk_per_trade + 1e-6


def test_kill_file_blocks_new_entries(tmp_path):
    feed = HistoricalFeed({"EURUSD": _h1(), "GBPUSD": _h1(seed=9)})
    broker = PaperBroker(feed, 50.0)
    cfg = _cfg(tmp_path)
    Path(cfg.kill_file).write_text("stop")
    _run_days(cfg, broker, feed, 60)
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    assert not [e for e in j if e["event"] == "ENTRY"]
    assert [e for e in j if e["event"] == "ENTRY_BLOCKED"]


def test_live_mode_requires_confirmation_and_gate(tmp_path, monkeypatch):
    feed = HistoricalFeed({"EURUSD": _h1(), "GBPUSD": _h1(seed=9)})
    broker = PaperBroker(feed, 50.0)
    cfg = _cfg(tmp_path, mode="live", gate_state_path=str(tmp_path / "none.json"))
    monkeypatch.delenv("FOXFOREX_LIVE_CONFIRM", raising=False)
    broker.advance(feed.bars("EURUSD", "D1").index[-1])
    with pytest.raises(SystemExit):
        A.run_once(broker, cfg, now=feed.bars("EURUSD", "D1").index[-1])
    monkeypatch.setenv("FOXFOREX_LIVE_CONFIRM", "yes")
    _run_days(cfg, broker, feed, 60)
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    assert not [e for e in j if e["event"] == "ENTRY"]  # gate closed: no forward evidence
    assert [e for e in j if e["event"] == "EDGE_GATE_CLOSED"]


def test_edge_gate_statistics():
    ok, info = A.edge_gate([{"r": 0.1}] * 10, 60, 0.1, 0.15)
    assert not ok and "need" in info["reason"]
    rng = np.random.default_rng(0)
    good = [{"r": float(x)} for x in rng.normal(0.4, 1.0, 200)]
    bad = [{"r": float(x)} for x in rng.normal(0.0, 1.0, 200)]
    assert A.edge_gate(good, 60, 0.1, 0.5)[0]
    assert not A.edge_gate(bad, 60, 0.1, 0.5)[0]


def test_absolute_floor_halts_even_without_state(tmp_path):
    feed = HistoricalFeed({"EURUSD": _h1(), "GBPUSD": _h1(seed=9)})
    broker = PaperBroker(feed, 30.0)  # account already at 30 USD vs 50 initial capital
    cfg = _cfg(tmp_path)
    out = _run_days(cfg, broker, feed, 30)
    assert out[-1]["halted"]
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    assert not [e for e in j if e["event"] == "ENTRY"]
