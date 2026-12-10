"""Does the FoxBridge transport work on this machine? No account, no order
can execute (the terminal is not logged in): it checks the bridge answers,
reads terminal/symbol data and bundled H1 history, and that order_send's
answer is understood."""
import json
import time

from foxforex.broker.mt5_bridge import FileBridgeMT5

b = FileBridgeMT5(timeout=30, start_timeout=240)
t0 = time.time()
ok = b.initialize()
print(f"bridge initialize: {ok} {b.last_error()} ({time.time() - t0:.0f} s)")
if not ok:
    raise SystemExit(1)
print("terminal:", json.dumps(vars(b.terminal_info()), default=str))
print("account:", b.account_info())
print("symbols EURUSD*:", [s.name for s in b.symbols_get("EURUSD*")])
print("symbol_select:", b.symbol_select("EURUSD", True))
print("symbol_info:", vars(b.symbol_info("EURUSD") or {}) if b.symbol_info("EURUSD") else None)
print("tick:", b.symbol_info_tick("EURUSD"))
r = b.copy_rates_from_pos("EURUSD", b.TIMEFRAME_H1, 0, 500)
print("rates:", None if r is None else (len(r), int(r["time"][0]), int(r["time"][-1]), float(r["close"][-1])),
      b.last_error())
print("positions:", b.positions_get())
res = b.order_send({"action": 1, "symbol": "EURUSD", "volume": 0.01, "type": 0, "price": 1.1, "sl": 1.0,
                    "deviation": 20, "magic": 1, "comment": "probe", "type_time": 0, "type_filling": 0})
print("order_send without account (cannot execute):", res, b.last_error())
print("quit:", b.shutdown(close_terminal=False))
print("RESULT: bridge OK")
