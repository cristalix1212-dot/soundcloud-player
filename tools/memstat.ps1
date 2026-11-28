param([string]$Label = "state", [int]$Samples = 5)

function Get-Tree {
    $apps = Get-CimInstance Win32_Process -Filter "Name='SoundCloudPlayer.exe'"
    $roots = @{}
    foreach ($a in $apps) { $roots[[int]$a.ProcessId] = $true }
    $appMb = 0.0
    foreach ($a in $apps) { $appMb += $a.WorkingSetSize / 1MB }

    $wv = Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'"
    $parent = @{}
    $mem = @{}
    foreach ($p in $wv) {
        $parent[[int]$p.ProcessId] = [int]$p.ParentProcessId
        $mem[[int]$p.ProcessId] = $p.WorkingSetSize / 1MB
    }
    function Test-Desc([int]$procId, [int]$depth = 0) {
        if ($depth -gt 8) { return $false }
        $pp = $parent[$procId]
        if (-not $pp) { return $false }
        if ($roots.ContainsKey($pp)) { return $true }
        return Test-Desc $pp ($depth + 1)
    }
    $wvMb = 0.0; $wvCount = 0
    foreach ($procId in @($mem.Keys)) {
        if (Test-Desc $procId) { $wvMb += $mem[$procId]; $wvCount++ }
    }
    [pscustomobject]@{
        App = [math]::Round($appMb, 1)
        WebView = [math]::Round($wvMb, 1)
        Procs = $wvCount
        Total = [math]::Round($appMb + $wvMb, 1)
    }
}

$acc = @{ App = 0.0; WebView = 0.0; Procs = 0.0; Total = 0.0 }
for ($i = 0; $i -lt $Samples; $i++) {
    $s = Get-Tree
    $acc.App += $s.App; $acc.WebView += $s.WebView; $acc.Procs += $s.Procs; $acc.Total += $s.Total
    Start-Sleep -Milliseconds 1500
}
"$Label app={0,6:N0} MB  webview={1,6:N0} MB ({2} proc)  TOTAL={3,6:N0} MB" -f `
    ($acc.App / $Samples), ($acc.WebView / $Samples), [math]::Round($acc.Procs / $Samples), ($acc.Total / $Samples)

