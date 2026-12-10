import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from foxforex import agent as A
from foxforex.broker.base import OrderRejected
from foxforex.broker.mt5 import MT5Broker
from foxforex.risk import RiskConfig
from tests.fake_mt5 import FakeMT5

WED_2005 = datetime(2026, 1, 14, 20, 5, tzinfo=timezone.utc).timestamp()   # Wednesday 20:05 UTC (winter)
SAT_NOON_JULY = datetime(2026, 7, 11, 12, 0, tzinfo=timezone.utc).timestamp()


def make(now=WED_2005, **kw):
    fake = FakeMT5(now, **kw)
    return fake, MT5Broker(fake, require="demo", clock=lambda: fake.now, sleep=lambda s: None)


def test_refuses_real_account_in_practice_mode():
    fake = FakeMT5(WED_2005, trade_mode=2)
    with pytest.raises(SystemExit, match="REEL"):
        MT5Broker(fake, require="demo", clock=lambda: fake.now)


def test_refuses_when_algo_trading_disabled():
    fake = FakeMT5(WED_2005, trade_allowed=False)
    with pytest.raises(SystemExit, match="Trading Algo"):
        MT5Broker(fake, clock=lambda: fake.now)


def test_symbol_resolution_with_broker_suffix():
    _, b = make()
    assert b.sym("EURUSD") == "EURUSD.pro"
    assert b.internal("EURUSD.pro") == "EURUSD"


def test_server_offset_detected_while_market_open_and_bars_in_utc():
    fake, b = make(offset_hours=2)
    assert b.server_offset_hours() == 2
    bars = b.candles("EURUSD", "H1", 50)
    assert bars.index[-1] == pd.Timestamp("2026-01-14 19:00", tz="UTC")  # last COMPLETE H1 bar
    d1 = b.candles("EURUSD", "D1", 30)
    assert d1.index[-1] == pd.Timestamp("2026-01-13 20:00", tz="UTC")    # Tue 20:00 -> Wed 20:00 bar
    assert (d1.index.hour == 20).all()


def test_server_offset_fallback_when_market_closed():
    fake, b = make(now=SAT_NOON_JULY, offset_hours=3)
    assert b.server_offset_hours() == 3  # New-York-close convention, US summer time


def test_account_converted_to_usd():
    fake, b = make(currency="EUR", equity=100_000.0)
    acct = b.account()
    assert acct.nav == pytest.approx(100_000 * 1.10)
    assert acct.currency == "USD"


def test_market_order_lots_stop_magic_and_filling():
    fake, b = make()
    f = b.market_order("EURUSD", 95_432, 1.08912345, tag="foxforex")
    req = fake.sent[-1]
    assert req["volume"] == pytest.approx(0.95)        # floored to volume_step
    assert req["sl"] == pytest.approx(1.08912)         # rounded to 5 digits
    assert req["magic"] == b.magic and req["type_filling"] == fake.ORDER_FILLING_FOK
    assert f.units == 95_000 and f.trade_id in {str(k) for k in fake.positions}
    with pytest.raises(OrderRejected, match="minimum"):
        b.market_order("EURUSD", 500, 1.09, tag="foxforex")
    with pytest.raises(OrderRejected, match="côté"):
        b.market_order("EURUSD", -10_000, 1.09, tag="foxforex")  # short with stop below price


def test_requote_is_retried():
    fake, b = make()
    fake.requotes = 2
    f = b.market_order("USDJPY", -20_000, 151.5, tag="foxforex")
    assert f.units == -20_000 and len(fake.sent) == 3


def test_positions_stop_update_close_and_exit_price():
    fake, b = make()
    f = b.market_order("GBPUSD", 10_000, 1.25, tag="foxforex")
    t = [x for x in b.open_trades() if x.trade_id == f.trade_id][0]
    assert t.tag == "foxforex" and t.symbol == "GBPUSD" and t.units == 10_000 and t.stop == pytest.approx(1.25)
    assert t.open_time == pd.Timestamp("2026-01-14 20:05", tz="UTC")
    b.set_stop(f.trade_id, 1.26)
    assert fake.positions[int(f.trade_id)].sl == pytest.approx(1.26)
    px = b.close_trade(f.trade_id)
    assert px == pytest.approx(fake.prices["GBPUSD.pro"] - 0.00006)
    assert b.exit_price(f.trade_id) == pytest.approx(px)


def test_agent_end_to_end_on_mt5_demo(tmp_path):
    fake, b = make(equity=100_000.0, currency="USD")
    cfg = A.AgentConfig(
        mode="practice", broker="mt5", symbols=["EURUSD", "GBPUSD", "USDJPY", "EURGBP"],
        initial_capital=100_000.0, state_path=str(tmp_path / "s.json"), journal_path=str(tmp_path / "j.jsonl"),
        kill_file=str(tmp_path / "KILL"),
        # z_entry=0 -> every symbol has a signal on the last bar (exercise the full path)
        strategy={"kind": "MeanReversion", "params": {"timeframe": "D1", "n": 20, "z_entry": 0.0, "adx_max": 100.0,
                                                      "stop_atr": 1.5, "max_hold": 5}},
        risk=RiskConfig(min_units=1000, unit_step=1000),
    )
    out = A.run_once(b, cfg, now=pd.Timestamp(WED_2005, unit="s", tz="UTC"))
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    entries = [e for e in j if e["event"] == "ENTRY"]
    assert entries, j[-3:]
    for e in entries:
        assert abs(e["units"]) % 1000 == 0
        assert e["risk_frac"] <= 0.0101
        pos = fake.positions[int(e["trade_id"])]
        assert pos.sl > 0 and pos.magic == b.magic
    # a position stopped out on the server is recorded with its real exit price
    first = entries[0]
    fake.stop_out(int(first["trade_id"]))
    fake.now += 3600
    A.run_once(b, cfg, now=pd.Timestamp(fake.now, unit="s", tz="UTC"))
    st = json.loads(Path(cfg.state_path).read_text())
    rec = [f for f in st["forward"] if f["symbol"] == first["symbol"]][0]
    assert rec["r"] == pytest.approx(-1.0, abs=0.15)  # stopped out ~ -1R
    assert out["mode"] == "practice"


# ------------------------------------------------------------ VPS robustness
def test_waits_for_terminal_started_by_initialize():
    fake = FakeMT5(WED_2005, connect_after=3)  # e.g. right after a VPS reboot
    naps = []
    b = MT5Broker(fake, clock=lambda: fake.now, sleep=naps.append)
    assert b.login == fake.acc.login and naps == [5.0, 5.0, 5.0]


def test_gives_up_cleanly_if_terminal_never_connects():
    fake = FakeMT5(WED_2005, connect_after=10**6)
    with pytest.raises(SystemExit, match="non connecté"):
        MT5Broker(fake, clock=lambda: fake.now, sleep=lambda s: None, connect_timeout_s=20)


def test_refuses_account_where_broker_forbids_algo_trading():
    fake = FakeMT5(WED_2005, trade_expert=False)
    with pytest.raises(SystemExit, match="trade_expert"):
        MT5Broker(fake, clock=lambda: fake.now)


def test_unsupported_filling_mode_falls_back_and_is_remembered():
    fake, b = make(accepted_fills=(1,))  # server only accepts IOC although the symbol advertises FOK
    b.market_order("EURUSD", 10_000, 1.09, tag="foxforex")
    assert [r["type_filling"] for r in fake.sent] == [fake.ORDER_FILLING_FOK, fake.ORDER_FILLING_IOC]
    b.market_order("EURUSD", 10_000, 1.09, tag="foxforex")
    assert fake.sent[-1]["type_filling"] == fake.ORDER_FILLING_IOC and len(fake.sent) == 3


def test_fill_price_taken_from_position_when_server_returns_zero():
    fake, b = make(zero_price_fills=True)
    f = b.market_order("EURUSD", 10_000, 1.09, tag="foxforex")
    assert f.price == pytest.approx(fake.positions[int(f.trade_id)].price_open) and f.price > 1
    assert f.units == 10_000


def test_check_verdict_lists_problems_in_plain_language():
    from foxforex.cli import check_problems

    fake, b = make(currency="USD", equity=100_000.0)
    cfg = A.AgentConfig(mode="practice", broker="mt5", symbols=["EURUSD", "GBPUSD"], initial_capital=100_000.0,
                        strategy={"kind": "MeanReversion", "params": {"timeframe": "D1", "n": 20, "z_entry": 2.0}},
                        risk=RiskConfig(min_units=1000, unit_step=1000))
    now = pd.Timestamp(WED_2005, unit="s", tz="UTC")
    info = b.diagnostics(cfg.symbols)
    assert info["d1_bars_available"] >= cfg.build_strategy().warmup() + 60 and info["terminal"]["connected"] is True
    assert check_problems(cfg, info, b.account().nav, now) == []
    # demo balance different from the config, a missing symbol, short and stale history
    bad = dict(info, symbols=dict(info["symbols"], GBPUSD={"error": "symbole GBPUSD introuvable"}),
               d1_bars_available=30, last_complete_D1_bar_utc="2026-01-02 20:00:00+00:00")
    probs = check_problems(cfg, bad, 10_000.0, now)
    assert any("initial_capital = 10000" in p for p in probs)
    assert any(p.startswith("GBPUSD") for p in probs)
    assert any("historique insuffisant" in p for p in probs)
    assert any("trop ancienne" in p for p in probs)
