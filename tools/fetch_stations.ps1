# Refresh stations.csv (network / market / call sign / channel) from Wikipedia's affiliate lists.
# Stations rarely change; run this every few months:  powershell -ExecutionPolicy Bypass -File tools\fetch_stations.ps1
$Root = Split-Path $PSScriptRoot
$Dir = Join-Path $env:TEMP 'epg-wiki'
New-Item -ItemType Directory -Force $Dir | Out-Null
$pages = [ordered]@{
    ABC = 'List of American Broadcasting Company television affiliates'
    CBS = 'List of CBS television affiliates'
    NBC = 'List of NBC television affiliates'
    FOX = 'List of Fox Broadcasting Company affiliates'
    CW = 'List of The CW affiliates'
    MNT = 'MyNetworkTV'
    PBS = 'List of PBS member stations'
    TELEMUNDO = 'List of Telemundo affiliates'
    UNIVISION = 'List of Univision affiliates'
}
foreach ($k in $pages.Keys) {
    $u = 'https://en.wikipedia.org/w/api.php?action=parse&format=json&formatversion=2&prop=text&redirects=1&page=' + [uri]::EscapeDataString($pages[$k])
    try {
        $r = Invoke-WebRequest $u -UseBasicParsing -TimeoutSec 60 -UserAgent 'iptv-epg-station-lookup/1.0'
        [IO.File]::WriteAllText("$Dir\$k.json", $r.Content, [Text.Encoding]::UTF8)
    } catch { Write-Output "$k : download failed ($($_.Exception.Message))" }
    Start-Sleep -Milliseconds 500
}
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -X utf8 "$Root\tools\build_stations.py" $Dir "$Root\stations.csv"
