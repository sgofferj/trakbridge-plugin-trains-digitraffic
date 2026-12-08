# Digitraffic Trains Plugin for TrakBridge

## Description
This plugin polls the [Fintraffic Digitraffic](https://www.digitraffic.fi/en/railway-traffic/)
railway GraphQL API and generates CoT (Cursor-on-Target) events for trains
currently running in Finland. Positions come from the trains' GPS units and are
updated roughly every 6 seconds.

Data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/):
**Data: Fintraffic / Digitraffic.**

## Configuration

All filters are optional and combined with **AND**. Each filter accepts a
comma-separated list and fnmatch-style wildcards (`*`, `?`). Matching is
case-insensitive. An empty filter matches everything.

| Field | Description | Default |
|-------|-------------|---------|
| Train Number Filter | Train numbers to show, e.g. `1,59,7*`. | (empty: all) |
| Train Type Filter | Train type codes (`trainType.name`), e.g. `IC,S,PYO`. | (empty: all) |
| Train Category Filter | Train categories (`trainType.trainCategory`), e.g. `Long-distance,Commuter`. | (empty: all) |
| Operator Filter | Operator short codes, e.g. `vr`. | (empty: all) |

## Features
- Real-time GPS positions for currently running Finnish trains.
- Flexible filtering by train number, train type, train category and operator.
- Train metadata (number, type, category, operator, departure date, commuter
  line, speed, course, fix time) included in the CoT remarks, tagged `#train`.
- Course is derived from consecutive GPS fixes, as Digitraffic delivers no
  heading.
- Stale fixes (older than 15 minutes) and trains without a GPS fix are skipped.
- No API key required; the plugin identifies itself with a `Digitraffic-User`
  header and requests gzip-compressed responses as required by Digitraffic.

## Example
To follow VR long-distance IC trains only:

- Operator Filter: `vr`
- Train Type Filter: `IC`
- Train Category Filter: `Long-distance`

To follow a single train number: set Train Number Filter to e.g. `59`.

## Notes
- CoT type is `a-f-G-E-V-C-M` (civilian rail vehicle; ATAK has no dedicated
  train type).
- UID: `trains-<operator>-<departureDate>-<trainNumber>`.
- Callsign: `<OPERATOR> <type-or-line> <trainNumber>`, e.g. `VR IC 1` or
  `VR Z 1234`.
- Night trains keep the departure date of their first departure; the UID stays
  stable across midnight.

## Copyright and License
Copyright Stefan Gofferje
Licensed under the Gnu General Public License Version 3 or higher.

## Changelog

### 0.1.1
- Train course (heading) is now derived from the last two GPS fixes of each
  train. Digitraffic's location data contains no bearing, so previously all
  trains were reported with course 0 (due north).
- Course is kept from the previous poll when a train stands still (duplicate
  fixes) and shown in the CoT remarks as `Course: <deg> deg`.
- Requires at least 10 m movement between fixes and ignores fixes more than
  120 s apart to avoid bogus bearings at stops.

### 0.1.0
- Initial release.
- Digitraffic railway GraphQL polling for currently running trains.
- Filters for train number, train type, train category and operator.
- Train metadata in CoT remarks with `#train` tag.
