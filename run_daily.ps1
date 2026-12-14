# Daily EPG build on this PC, published to GitHub Pages:
#   Strong8K: https://sjrtx.github.io/EPG/guide.xml.gz
#   Trex:     https://sjrtx.github.io/EPG/trex.xml.gz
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
    Copy-Item "$Root\public\*.xml.gz" $Pub
    # uncompressed copies too: players that judge compression by the link's ending (short links) need plain .xml
    foreach ($gz in Get-ChildItem "$Pub\*.xml.gz") {
        $in = [IO.File]::OpenRead($gz.FullName)
        $out = [IO.File]::Create(($gz.FullName -replace '\.gz$', ''))
        $z = New-Object IO.Compression.GZipStream($in, [IO.Compression.CompressionMode]::Decompress)
        $z.CopyTo($out); $z.Close(); $out.Close(); $in.Close()
        # TiviMate failed on gzip behind the is.gd links: serve plain XML at the .xml.gz addresses too
        Copy-Item ($gz.FullName -replace '\.gz$', '') $gz.FullName -Force
    }
    # short names, no link shortener needed (VPN blockers often block is.gd): /s.xml = Strong8K, /t.xml = Trex
    if (Test-Path "$Pub\guide.xml") { Copy-Item "$Pub\guide.xml" "$Pub\s.xml" }
    if (Test-Path "$Pub\trex.xml")  { Copy-Item "$Pub\trex.xml"  "$Pub\t.xml" }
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
