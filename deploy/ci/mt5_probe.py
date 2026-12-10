"""Can MetaTrader 5 be driven from Python on this machine? No account, no order.

Starts the terminal through the official package (start-up dialogs are closed
by mt5_dialogs.ps1), then tries a login with a fake account on MetaQuotes'
public demo server: "authorization failed" means the trade servers are
reachable, "no connection" means they are not."""
import json
import os
import time

import MetaTrader5 as mt5

path = os.environ["MT5_PATH"]
print("package version:", mt5.__version__)
t0 = time.time()
ok = mt5.initialize(path=path, timeout=240000)
print(f"initialize: {ok} {mt5.last_error()} ({time.time() - t0:.0f} s)")
if ok:
    t = mt5.terminal_info()
    keys = ("name", "company", "build", "connected", "trade_allowed", "path")
    print("terminal:", json.dumps({k: getattr(t, k, None) for k in keys}, default=str))
    t0 = time.time()
    ok2 = mt5.login(10000001, password="not-a-password", server="MetaQuotes-Demo", timeout=60000)
    print(f"login with a fake account on MetaQuotes-Demo: {ok2} {mt5.last_error()} ({time.time() - t0:.0f} s)")
    mt5.shutdown()
print("RESULT:", "python link OK" if ok else "python link FAILED")
