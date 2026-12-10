"""Python stand-in for FoxBridge.mq5: answers the agent's request files with
the same formats as the MQL5 script (JSON; rates = JSON header + CSV rows,
CRLF line ends), backed by FakeMT5. Lets the file transport be tested on any OS."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path


class FakeBridgeServer(threading.Thread):
    def __init__(self, fake, directory: Path):
        super().__init__(daemon=True)
        self.fake, self.dir = fake, Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stopped = False
        self.commands: list[str] = []

    def stop(self):
        self.stopped = True
        self.join(timeout=2)

    def run(self):
        while not self.stopped:
            for req in sorted(self.dir.glob("req_*.txt")):
                text = req.read_bytes().decode("ascii")
                req.unlink()
                p = dict(line.split("=", 1) for line in text.split("\r\n") if "=" in line)
                rid = req.name[4:-4]
                self.commands.append(p["cmd"])
                body = self.handle(p)
                tmp = self.dir / f"tmp_{rid}.txt"
                tmp.write_bytes(body.encode("latin-1"))
                os.replace(tmp, self.dir / f"resp_{rid}.txt")
                if p["cmd"] == "quit":
                    return
            time.sleep(0.002)

    def handle(self, p: dict) -> str:  # noqa: C901 - a dispatcher, like the MQL5 one
        f, cmd = self.fake, p["cmd"]
        if cmd == "ping":
            return json.dumps({"ok": True, "build": 6388})
        if cmd == "account_info":
            a = f.account_info()
            return json.dumps(dict(a._asdict(), trade_allowed=True) if a else {"login": 0})
        if cmd == "terminal_info":
            return json.dumps(dict(f.term._asdict(), name="MetaTrader 5", build=6388))
        if cmd == "symbols":
            stem = p.get("group", "*").replace("*", "")
            return json.dumps([{"name": n} for n in f.prices if n.startswith(stem)])
        if cmd == "symbol_info":
            i = f.symbol_info(p["name"])
            return json.dumps(i._asdict() if i else None)
        if cmd == "symbol_select":
            return json.dumps(f.symbol_select(p["name"], p.get("enable") == "1"))
        if cmd == "tick":
            t = f.symbol_info_tick(p["name"])
            return json.dumps(t._asdict() if t else None)
        if cmd == "rates":
            r = f.copy_rates_from_pos(p["name"], f.TIMEFRAME_H1, 0, int(p["count"]))
            rows = "".join(f"{x['time']},{x['open']:.10f},{x['high']:.10f},{x['low']:.10f},{x['close']:.10f},"
                           f"{x['tick_volume']},{x['spread']},{x['real_volume']}\r\n" for x in r)
            return json.dumps({"n": len(r), "err": 0}) + "\r\n" + rows
        if cmd == "positions":
            t = int(p.get("ticket", "0") or 0)
            ps = f.positions_get(symbol=p.get("symbol") or None, ticket=t or None)
            return json.dumps([x._asdict() for x in ps])
        if cmd == "deals":
            return json.dumps([d._asdict() for d in f.history_deals_get(position=int(p["position"]))])
        if cmd == "order_send":
            ints = ("action", "type", "deviation", "magic", "type_time", "type_filling", "position")
            req = {k: (int(v) if k in ints else v if k in ("symbol", "comment") else float(v)) for k, v in p.items()
                   if k != "cmd"}
            if not req.get("position"):
                req.pop("position", None)  # MQL5 sends position=0 for an opening deal
            r = f.order_send(req)
            return json.dumps(dict(r._asdict(), sent=r.retcode in (10009, 10010), last_error=0))
        if cmd == "quit":
            return json.dumps({"ok": True})
        return json.dumps({"error": f"unknown command {cmd}"})
