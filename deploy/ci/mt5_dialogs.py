"""Close the MT5 terminal's start-up dialogs ("Open an Account" wizard,
LiveUpdate restart prompt) that keep a fresh install from answering the
Python link. Only windows OWNED by another window (dialogs) and with a known
title are closed - never the terminal's main window. Windows only.

    python -u mt5_dialogs.py [minutes]
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindow.restype = wt.HWND
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindow.argtypes = [wt.HWND]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
WM_CLOSE, WM_COMMAND, IDCANCEL, GW_OWNER = 0x0010, 0x0111, 2, 4
DIALOGS = {"Open an Account", "Welcome to LiveUpdate"}


def terminal_pids() -> set[int]:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return {int(line.split('","')[1]) for line in out.splitlines() if line.lower().startswith('"terminal64')}


def windows(pids: set[int]) -> list[tuple[int, str, bool]]:
    found = []

    def cb(h, _):
        if user32.IsWindowVisible(h):
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(h, buf, 256)
                found.append((h, buf.value, bool(user32.GetWindow(h, GW_OWNER))))
        return True

    user32.EnumWindows(ENUM(cb), 0)
    return found


def main(minutes: float) -> None:
    end, last, beat = time.time() + minutes * 60, None, 0.0
    while time.time() < end:
        pids = terminal_pids()
        wins = windows(pids) if pids else []
        state = sorted((t, o) for _, t, o in wins)
        if state != last:
            print(time.strftime("%H:%M:%S"), "terminal pids", sorted(pids), "windows", state, flush=True)
            last = state
        for h, title, owned in wins:
            if owned and title in DIALOGS:
                user32.PostMessageW(h, WM_CLOSE, 0, 0)
                time.sleep(1.5)
                if user32.IsWindow(h) and user32.IsWindowVisible(h):
                    user32.PostMessageW(h, WM_COMMAND, IDCANCEL, 0)
                print(time.strftime("%H:%M:%S"), f"closed '{title}'", flush=True)
        if time.time() - beat > 60:
            print(time.strftime("%H:%M:%S"), "alive", flush=True)
            beat = time.time()
        time.sleep(2)


if __name__ == "__main__":
    main(float(sys.argv[1]) if len(sys.argv) > 1 else 20)
