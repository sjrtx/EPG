# IPTV EPG builder

Builds guides on this PC every day at 12:00 and publishes them for TiviMate:
- Strong8K: **https://sjrtx.github.io/EPG/guide.xml.gz** (config.json, channel_map.csv)
- Trex: **https://sjrtx.github.io/EPG/trex.xml.gz** (config.trex.json, channel_map.trex.csv)

Each run re-reads both channel lists, so new, removed and renamed channels are picked up automatically;
the log lists what changed. If one service fails, its previous guide stays online.

Guides go up to 3 days ahead (`days` in config.json), as far as the sources publish for each channel. `s.xml.gz` / `t.xml.gz` (zipped, all days) and `s.xml` / `t.xml` (plain, cut to fit GitHub's 100 MB limit),
so TiviMate must refresh every 24 hours. Two missed daily runs in a row = blank guide until the next run.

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
1. The service's own EPG, then epgshare US / sports / locals, iptv-epg.org, EPGTalk, the other service's EPG, then the free-streaming guides. myepg ended 12/16/26. Name fixes live in `aliases.csv`.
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

Channels outside `include_groups` (other countries, PPV, 24/7) get the service's own listings (about 1 day), in the zipped guides only (`other_channels_from`).

Cross-service: each build also reads the other service's channel map and last guide (`other_map`, `other_guide`) to fill channels it has no match for, continue short listings, and replace logos that many unrelated channels share. `logo_overrides.csv` forces a logo by cleaned-up channel name.
