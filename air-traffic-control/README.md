# Air traffic control — flight track data

The script that builds the flight-track database used in the video
*How Does Air Traffic Control Work? The Hidden Map Above You* (Hidden Maps #1): https://youtu.be/j7BVoIjnqUo

## Source and attribution

Flight tracks contain information from **adsb.lol globe_history** (https://github.com/adsblol/globe_history_2026),
made available under the **Open Database License (ODbL) v1.0** — https://opendatacommons.org/licenses/odbl/1-0/ .
The derived database is offered under the same license; see [LICENSE](LICENSE). Following ODbL section 4.6(b), we publish the
method of making it (the script below) rather than the files themselves: anyone can rebuild the exact days from the public adsb.lol releases.

## What is here

| Path | What |
| --- | --- |
| `scripts/adsb_day.py` | Streams one day of adsb.lol `globe_history` (two `.tar` parts, about 3.5 GB) without unpacking to disk, keeps tracks inside a bounding box, resamples them and writes a compact binary. Python standard library only. |
| `adsb-2026-11-06-na`, `adsb-2026-11-13-na` | The two derived days used in the video (North America, `-135 15 -50 60`, 20 s steps, 2 s inside a JFK box, plus 6 h of the next day). Not stored here (about 290 MB each); rebuild them with the command under *Reproduce*. |
| `SOURCES.md` | Every clip and photo in the video, with credit, license and link. |

## Privacy

Aggregated tracks only. The script's output keeps **no ICAO hex address, registration, callsign or owner** — each track keeps only a class
(airline, other fixed-wing, helicopter, military). The video does not label private aircraft.

## Format (`charted.tracks/1`)

The `.json` lists byte offsets of little-endian arrays in the `.bin`:
`trackStart` Uint32[nTracks+1], `trackClass` Uint8[nTracks], `lon`/`lat` Float32 (degrees), `alt` Float32 (metres, pressure altitude, 0 on ground),
`t` Float32 (seconds from `t0`, UTC midnight of the day), `flags` Uint8 (bit0 on ground, bit1 segment start), and on 2026-11-13 also `gs` Float32 (ground speed, knots).

## Reproduce

```bash
python3 scripts/adsb_day.py --date 2026-11-13 --out data/adsb-2026-11-13-na --bbox -135 15 -50 60 --step 20 --gap 600 --next-hours 6 --hires-bbox -74.3 40.5 -73.6 40.9
```
