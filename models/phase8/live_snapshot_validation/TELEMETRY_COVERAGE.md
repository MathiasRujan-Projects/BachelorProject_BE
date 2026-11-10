# Telemetry coverage for the race

Parsers already accept the 2026 layout for session, lap data (24 cars), participants, car status, session history, events, car damage, tyre sets (player), and car telemetry 2. Packet 15 (lap positions) has a decoder and segment merge. No real F1 26 capture in this project has shown that packet. Do not treat the unit fixtures as proof the game sends it.

Live opponent fields used by the snapshot:

| Field | Source label |
|---|---|
| Position and gaps | `observed_udp` or `estimated_from_distance` |
| Last lap, pit status | lap data |
| Compound and tyre age | car status |
| Restricted fuel or wear | not treated as a real zero |

`estimated_from_distance` stays unusable for a timing call. The game pit-rejoin value is stored under `reference`, not as the answer.

Player car index comes from the packet header. Opponent rows exclude that index.
