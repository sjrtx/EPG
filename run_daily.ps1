# Daily EPG build on this PC, published to https://sjrtx.github.io/EPG/guide.xml.gz
# Run by the "IPTV EPG daily" scheduled task. Log: logs\last_run.log
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Py   = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$Git  = 'C:\Program Files\Git\cmd\git.exe'
$Repo = 'https://github.com/sjrtx/EPG.git'
New-Item -ItemType Directory -Force "$Root\logs" | Out-Null
Start-Transcript -Path "$Root\logs\last_run.log" -Force | Out-Null
$env:GIT_TERMINAL_PROMPT = '0'
try {
    Set-Location $Root
    . "$Root\secrets.local.ps1"

    # 1. build
    & $Py -X utf8 build_epg.py
    if ($LASTEXITCODE -ne 0) { throw "build_epg.py failed (exit $LASTEXITCODE); yesterday's guide stays up" }

    # 2. keep channel_map.csv (your fixes + new matches) in the repo
    & $Git add channel_map.csv
    & $Git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) {
        & $Git commit -q -m "Update channel map"
        & $Git push -q origin main
    }

    # 3. publish the guide: gh-pages branch holds only today's file (no history, repo stays small)
    $Pub = Join-Path $env:TEMP 'epg-publish'
    if (Test-Path $Pub) { Remove-Item -Recurse -Force $Pub }
    New-Item -ItemType Directory $Pub | Out-Null
    Copy-Item "$Root\public\guide.xml.gz" $Pub
    New-Item -ItemType File "$Pub\.nojekyll" | Out-Null
    & $Git -C $Pub init -q -b gh-pages
    & $Git -C $Pub add -A
    & $Git -C $Pub -c user.name=sjrtx -c user.email=sjrtx@users.noreply.github.com commit -q -m "Guide $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    & $Git -C $Pub push -q -f $Repo gh-pages
    if ($LASTEXITCODE -ne 0) { throw "push to gh-pages failed (exit $LASTEXITCODE)" }
    Write-Output "OK: guide published $(Get-Date)"
}
catch {
    Write-Output "FAILED: $_"
    exit 1
}
finally {
    Stop-Transcript | Out-Null
}
