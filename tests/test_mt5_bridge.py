"""MT5 through the FoxBridge file transport (MQL5 side emulated by fake_bridge)."""
import json
from pathlib import Path

import pandas as pd
import pytest

from foxforex import agent as A
from foxforex.broker.mt5 import MT5Broker
from foxforex.broker.mt5_bridge import FileBridgeMT5
from foxforex.risk import RiskConfig
from tests.fake_bridge import FakeBridgeServer
from tests.fake_mt5 import FakeMT5
from tests.test_mt5 import WED_2005


@pytest.fixture
def bridged(tmp_path):
    fake = FakeMT5(WED_2005, currency="USD", equity=100_000.0)
    srv = FakeBridgeServer(fake, tmp_path / "FoxBridge")
    srv.start()
    bridge = FileBridgeMT5(tmp_path / "FoxBridge", timeout=5, start_timeout=5)
    b = MT5Broker(bridge, require="demo", clock=lambda: fake.now, sleep=lambda s: None)
    yield fake, b, srv
    srv.stop()


def test_bridge_gives_same_bars_as_direct_api(bridged):
    fake, b, _ = bridged
    direct = MT5Broker(fake, require="demo", clock=lambda: fake.now, sleep=lambda s: None)
    for tf in ("H1", "D1"):
        x, y = b.candles("EURUSD", tf, 60), direct.candles("EURUSD", tf, 60)
        pd.testing.assert_frame_equal(x, y, check_freq=False)
    assert b.sym("GBPUSD") == "GBPUSD.pro"
    assert b.server_offset_hours() == 2


def test_bridge_order_lifecycle(bridged):
    fake, b, _ = bridged
    f = b.market_order("EURUSD", 20_000, 1.09, tag="foxforex")
    req = fake.sent[-1]
    assert req["volume"] == pytest.approx(0.2) and req["sl"] == pytest.approx(1.09) and "position" not in req
    t = [x for x in b.open_trades() if x.trade_id == f.trade_id][0]
    assert t.units == 20_000 and t.tag == "foxforex" and t.stop == pytest.approx(1.09)
    b.set_stop(f.trade_id, 1.095)
    assert fake.positions[int(f.trade_id)].sl == pytest.approx(1.095)
    px = b.close_trade(f.trade_id)
    assert b.exit_price(f.trade_id) == pytest.approx(px)
    assert not [x for x in b.open_trades() if x.trade_id == f.trade_id]


def test_bridge_timeout_is_reported_not_hung(tmp_path):
    bridge = FileBridgeMT5(tmp_path / "nobody", timeout=0.3, start_timeout=0.6)
    assert bridge.initialize() is False
    assert "FoxBridge" in bridge.last_error()[1]
    assert not list((tmp_path / "nobody").glob("req_*"))  # unanswered requests are withdrawn


def test_agent_end_to_end_over_bridge(bridged, tmp_path):
    fake, b, srv = bridged
    cfg = A.AgentConfig(
        mode="practice", broker="mt5", symbols=["EURUSD", "GBPUSD", "USDJPY", "EURGBP"],
        initial_capital=100_000.0, state_path=str(tmp_path / "s.json"), journal_path=str(tmp_path / "j.jsonl"),
        kill_file=str(tmp_path / "KILL"),
        strategy={"kind": "MeanReversion", "params": {"timeframe": "D1", "n": 20, "z_entry": 0.0, "adx_max": 100.0,
                                                      "stop_atr": 1.5, "max_hold": 5}},
        risk=RiskConfig(min_units=1000, unit_step=1000),
    )
    A.run_once(b, cfg, now=pd.Timestamp(WED_2005, unit="s", tz="UTC"))
    j = [json.loads(line) for line in Path(cfg.journal_path).read_text().splitlines()]
    entries = [e for e in j if e["event"] == "ENTRY"]
    assert entries
    for e in entries:
        pos = fake.positions[int(e["trade_id"])]
        assert pos.sl > 0 and pos.magic == b.magic
    assert "order_send" in srv.commands and "rates" in srv.commands
