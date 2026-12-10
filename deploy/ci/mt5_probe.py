"""Can MetaTrader 5 run on this machine? Uses no account and places no order.

1. starts the terminal through the official Python package;
2. tries to log in to MetaQuotes' public demo server with a fake account:
   "authorization failed" proves the trade servers are reachable."""
import json
import os
import sys

import MetaTrader5 as mt5

path = os.environ.get("MT5_PATH")
ok = mt5.initialize(path=path, portable=True, timeout=120000) if path else mt5.initialize(timeout=120000)
print("initialize:", ok, mt5.last_error())
if not ok:
    sys.exit(1)
t = mt5.terminal_info()
keys = ("name", "company", "build", "path", "connected", "trade_allowed", "community_account")
print("terminal:", json.dumps({k: getattr(t, k, None) for k in keys}, default=str))
print("package version:", mt5.__version__)
ok = mt5.login(10000001, password="not-a-password", server="MetaQuotes-Demo", timeout=60000)
print("login with a fake account on MetaQuotes-Demo:", ok, mt5.last_error())
mt5.shutdown()
