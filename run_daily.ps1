# Daily EPG build on this PC, published to GitHub Pages:
#   Strong8K: http://sjrtx.github.io/EPG/s.xml.gz
#   Trex:     http://sjrtx.github.io/EPG/t.xml.gz
# Run by the "IPTV EPG daily" scheduled task. Log: logs\last_run.log
# One service failing keeps its previous guide online; the other still updates.
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Py   = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$Git  = 'C:\Program Files\Git\cmd\git.exe'
$Repo = 'https://github.com/sjrtx/EPG.git'
$Profiles = @(
    @{ Name = 'Strong8K'; Config = 'config.json';      Map = 'channel_map.csv' },
    @{ Name = 'Trex';     Config = 'config.trex.json'; Map = 'channel_map.trex.csv' }
)
New-Item -ItemType Directory -Force "$Root\logs", "$Root\public" | Out-Null
Start-Transcript -Path "$Root\logs\last_run.log" -Force | Out-Null
$env:GIT_TERMINAL_PROMPT = '0'
$failed = @()
try {
    Set-Location $Root
    . "$Root\secrets.local.ps1"

    # 1. build each service (each writes its own file in public\)
    foreach ($p in $Profiles) {
        Write-Output "===== $($p.Name) ====="
        & $Py -X utf8 build_epg.py --config $p.Config
        if ($LASTEXITCODE -ne 0) { $failed += $p.Name; Write-Output "$($p.Name) FAILED (exit $LASTEXITCODE); keeping its previous guide" }
    }
    if ($failed.Count -eq $Profiles.Count) { throw "every build failed" }

    # 2. keep the channel maps (your fixes + new matches) in the repo
    foreach ($p in $Profiles) { if (Test-Path $p.Map) { & $Git add $p.Map } }
    & $Git add aliases.csv
    if (Test-Path "$Root\logos") { & $Git add logos }   # saved logos are served from the repo
    & $Git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) {
        & $Git commit -q -m "Update channel maps and saved logos"
        & $Git push -q origin main
    }

    # 3. publish every guide in public\: gh-pages holds only the latest files (no history, repo stays small)
    $Pub = Join-Path $env:TEMP 'epg-publish'
    if (Test-Path $Pub) { Remove-Item -Recurse -Force $Pub }
    New-Item -ItemType Directory $Pub | Out-Null
    # s = Strong8K, t = Trex. s.xml.gz / t.xml.gz are real gzip with every day (TiviMate loads these, confirmed 12/16/26);
    # s.xml / t.xml are plain, cut to fit GitHub's 100 MB. guide.* / trex.* are the older addresses, plain XML at both
    # (gzip failed behind the is.gd links).
    foreach ($g in @(@('guide', 's'), @('trex', 't'))) {
        if (Test-Path "$Root\public\$($g[0]).xml.gz") { Copy-Item "$Root\public\$($g[0]).xml.gz" "$Pub\$($g[1]).xml.gz" }
        if (Test-Path "$Root\public\$($g[0]).xml") {
            foreach ($n in "$($g[1]).xml", "$($g[0]).xml", "$($g[0]).xml.gz") { Copy-Item "$Root\public\$($g[0]).xml" "$Pub\$n" }
        }
    }
    if (Test-Path "$Root\public\nfl.json") { Copy-Item "$Root\public\nfl.json" "$Pub\nfl.json" }   # NFL games by local station, for Signal Fox
    if (Test-Path "$Root\sources.json") { Copy-Item "$Root\sources.json" "$Pub\sources.json" }   # where FoxBox asks for game schedules and scores
    New-Item -ItemType File "$Pub\.nojekyll" | Out-Null
    & $Git -C $Pub init -q -b gh-pages
    & $Git -C $Pub add -A
    & $Git -C $Pub -c user.name=sjrtx -c user.email=sjrtx@users.noreply.github.com commit -q -m "Guides $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    & $Git -C $Pub push -q -f $Repo gh-pages
    if ($LASTEXITCODE -ne 0) { throw "push to gh-pages failed (exit $LASTEXITCODE)" }
    if ($failed) { Write-Output "PARTIAL: published, but $($failed -join ', ') failed $(Get-Date)"; exit 1 }
    Write-Output "OK: guides published $(Get-Date)"
}
catch {
    Write-Output "FAILED: $_"
    exit 1
}
finally {
    Stop-Transcript | Out-Null
}
