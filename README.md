# IPTV EPG builder

Builds a 7-day guide for the Strong8K channel list on this PC every day at 12:00 and publishes it to
**https://sjrtx.github.io/EPG/guide.xml.gz** for TiviMate.

The provider blocks GitHub's servers, so the build runs here; GitHub only hosts the finished file
(branch `gh-pages`, replaced each day, no history).

## Files
- `run_daily.ps1`: the daily job (build, save `channel_map.csv`, publish). Log: `logs\last_run.log`.
- `secrets.local.ps1`: your provider + myepg links (with your login). Never uploaded (.gitignore).
- `build_epg.py`: reads channels through the provider's app API, matches them to the guide feeds, writes the guide.
- `config.json`: guide sources in priority order, channel groups to include, days of listings.
- `channel_map.csv`: one row per channel and what it matched.
- Scheduled task **IPTV EPG daily** (Task Scheduler): runs `run_daily.ps1` at 12:00; if the PC was off, as soon as it is on.

## Matching order
1. myepg (built for this provider: names match exactly), then provider EPG, then epgshare US / sports / locals.
2. Per channel: same ID, then same cleaned-up name, then station call sign (KHOU, KPRC...), then close spelling.

## Fixing a channel
In `channel_map.csv`: put the right ID in `epg_id`, its source in `source`, and `manual` in `method`;
or `skip` for channels that should have no guide. Those rows are never overwritten.

## Groups
`include_groups` / `exclude_groups` in config.json match the provider's group names
(currently the US network, local, entertainment, sports, news, movies, kids and Spanish groups; no PPV or 24/7).

## Run it now
`powershell -ExecutionPolicy Bypass -File run_daily.ps1`, or in Task Scheduler right-click **IPTV EPG daily** > Run.

## TiviMate
Settings > Playlists > (your playlist) > EPG sources > add `https://sjrtx.github.io/EPG/guide.xml.gz`, update every 24 hours.
