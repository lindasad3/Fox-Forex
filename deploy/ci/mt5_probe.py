"""Can MetaTrader 5 be driven from Python on this machine? No account, no order.

Tries several ways to attach to the terminal, then a login with a fake account
on MetaQuotes' public demo server ("authorization failed" = servers reachable)."""
import json
import os
import subprocess
import time

import MetaTrader5 as mt5

path = os.environ["MT5_PATH"]
print("package version:", mt5.__version__)


def kill():
    subprocess.run(["taskkill", "/F", "/IM", "terminal64.exe"], capture_output=True)
    time.sleep(5)


def show(tag, ok):
    print(f"[{tag}] initialize: {ok} {mt5.last_error()}")
    if ok:
        t = mt5.terminal_info()
        keys = ("name", "company", "build", "connected", "trade_allowed", "path", "data_path")
        print(f"[{tag}] terminal:", json.dumps({k: getattr(t, k, None) for k in keys}, default=str))
        print(f"[{tag}] account:", mt5.account_info())
    return ok


variants = [
    ("attach-running-portable", dict(path=path, portable=True, timeout=60000), False),
    ("fresh-default", dict(path=path, timeout=120000), True),
    ("fresh-portable", dict(path=path, portable=True, timeout=120000), True),
    ("fresh-with-login", dict(path=path, login=10000001, password="not-a-password", server="MetaQuotes-Demo",
                              timeout=120000), True),
]
good = None
for tag, kw, fresh in variants:
    if fresh:
        kill()
    t0 = time.time()
    ok = show(tag, mt5.initialize(**kw))
    print(f"[{tag}] {time.time() - t0:.0f} s")
    if ok:
        good = tag
        ok = mt5.login(10000001, password="not-a-password", server="MetaQuotes-Demo", timeout=60000)
        print(f"[{tag}] login with a fake account on MetaQuotes-Demo: {ok} {mt5.last_error()}")
        mt5.shutdown()
        break
    mt5.shutdown()
print("RESULT:", good or "no variant could attach")
