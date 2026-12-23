# Track map editor backups (build-2.3)

Seven `.json.bak` files preserved byte-identically from tag baseline commit `1d0676f`. They are **not** served by the API (`main.py` lists only `track-map-configs/*.json`).

| File | Notes |
| --- | --- |
| `las_vegas.json.bak`, `madrid.json.bak`, `monaco.json.bak`, `silverstone.json.bak` | Same content as the live `track-map-configs/<name>.json` on baseline |
| `melbourne.json.bak` | Differs from `melbourne.json` |
| `melbourne.main.json.bak`, `shanghai.main.json.bak` | No matching non-`.bak` config in `track-map-configs/` |