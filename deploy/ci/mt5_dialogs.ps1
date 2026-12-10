# Closes the MT5 terminal's start-up dialogs ("Open an Account" wizard,
# LiveUpdate restart prompt...) that block the Python link on a fresh install.
# Runs in the background for -Minutes, logging what it closes.
param([int]$Minutes = 20)
Add-Type @"
using System; using System.Text; using System.Runtime.InteropServices;
public static class MtWin {
    public delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
}
"@
$titles = @("Open an Account", "Welcome to LiveUpdate", "LiveUpdate")
$end = (Get-Date).AddMinutes($Minutes)
while ((Get-Date) -lt $end) {
    $script:pids = @(Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { [uint32]$_.Id })
    if ($script:pids.Count -gt 0) {
        $found = New-Object System.Collections.ArrayList
        $cb = [MtWin+EnumProc] {
            param($h, $l)
            if ([MtWin]::IsWindowVisible($h)) {
                $sb = New-Object System.Text.StringBuilder 256
                [void][MtWin]::GetWindowText($h, $sb, 256)
                [uint32]$p = 0
                [void][MtWin]::GetWindowThreadProcessId($h, [ref]$p)
                if ($script:pids -contains $p -and $titles -contains $sb.ToString()) { [void]$found.Add(@($h, $sb.ToString())) }
            }
            return $true
        }
        [void][MtWin]::EnumWindows($cb, [IntPtr]::Zero)
        foreach ($w in $found) {
            [void][MtWin]::PostMessage($w[0], 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)  # WM_CLOSE
            Write-Output "$(Get-Date -Format HH:mm:ss) closed '$($w[1])'"
        }
    }
    Start-Sleep -Seconds 2
}
