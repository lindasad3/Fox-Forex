# Closes the MT5 terminal's start-up dialogs ("Open an Account" wizard,
# LiveUpdate restart prompt...) that block the Python link on a fresh install.
# Only windows OWNED by the terminal's main window (dialogs) are considered,
# never the main window itself. Runs in the background for -Minutes.
param([int]$Minutes = 20)
Add-Type -TypeDefinition @"
using System; using System.Collections.Generic; using System.Text; using System.Runtime.InteropServices;
public static class MtWin {
    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    public static string[] Scan(uint[] pids, string[] closeTitles) {
        var res = new List<string>();
        EnumWindows(delegate (IntPtr h, IntPtr l) {
            if (!IsWindowVisible(h)) return true;
            uint pid; GetWindowThreadProcessId(h, out pid);
            if (Array.IndexOf(pids, pid) < 0) return true;
            var t = new StringBuilder(256); GetWindowText(h, t, 256);
            var c = new StringBuilder(256); GetClassName(h, c, 256);
            bool owned = GetWindow(h, 4) != IntPtr.Zero;  // GW_OWNER: dialogs have an owner, the main window has none
            string title = t.ToString();
            if (owned && Array.IndexOf(closeTitles, title) >= 0) {
                PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero);  // WM_CLOSE
                res.Add("closed '" + title + "' [" + c + "]");
            } else {
                res.Add("seen '" + title + "' [" + c + "] owned=" + owned);
            }
            return true;
        }, IntPtr.Zero);
        return res.ToArray();
    }
}
"@
$titles = [string[]]@("Open an Account", "Welcome to LiveUpdate")
$end = (Get-Date).AddMinutes($Minutes)
$last = ""
while ((Get-Date) -lt $end) {
    $pids = [uint32[]]@(Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    if ($pids.Count -gt 0) {
        $r = [MtWin]::Scan($pids, $titles)
        $now = ($r | Sort-Object) -join " | "
        if ($now -ne $last) { Write-Output "$(Get-Date -Format HH:mm:ss) $now"; $last = $now }
    }
    Start-Sleep -Seconds 2
}
