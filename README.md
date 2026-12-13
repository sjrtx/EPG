# IPTV EPG builder

Builds a guide (`guide.xml.gz`) for your playlist once a day on GitHub and hosts it at
`https://<your-github-name>.github.io/<repo>/guide.xml.gz` for TiviMate.

## Files
- `build_epg.py`: downloads playlist + guide sources, matches channels, writes the guide.
- `config.json`: guide sources (in priority order), group filters, days of listings.
- `channel_map.csv`: created on the first run. One row per playlist channel.
- `.github/workflows/build.yml`: runs daily at 3 AM Central, plus a manual "Run workflow" button.

## Secrets (GitHub repo > Settings > Secrets and variables > Actions)
- `PLAYLIST_URL`: your M3U link (the one with your username/password).
- `PROVIDER_EPG_URL`: your provider's EPG link, if they have one (often `.../xmltv.php?username=..&password=..`).
Secrets never appear in the code, the logs or the published guide.

## Fixing a channel
Open `channel_map.csv` (Excel is fine). For a wrong or missing match:
- put the right ID in `epg_id`, the source name in `source`, and set `method` to `manual`; or
- set `method` to `skip` for channels that should have no guide (PPV, 24/7).
Rows marked `manual` or `skip` are never overwritten. `suggestion` shows the nearest miss.

## Filters
`include_groups` / `exclude_groups` in config.json take patterns matched against group-title,
e.g. `"include_groups": ["^US", "Sports"]`, `"exclude_groups": ["PPV", "24/7", "Adult"]`.

## TiviMate
Settings > Playlists > (your playlist) > EPG sources > add the Pages URL. Set the EPG update interval to 24 hours.

## Local test
`python build_epg.py --config tests/config.test.json`
