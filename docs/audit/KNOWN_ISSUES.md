# Known issues and limitations

| Area | Limitation |
| --- | --- |
| Live ML accuracy | Ridge/naive baselines documented as weak vs persistence; Phase 5 authority is rules + pit window, not live ridge scores |
| Postgres schema | Full Timescale DDL not in repo; operators use sanitised exports per `docs/REPLAY.md` |
| ElevenLabs-Radio | CI slow replay may log missing local clip library; tests tolerate absence |
| Safe regression | Six tests excluded by name (DB mutation / corpus prepare) |
| Python version | Local audit used 3.12; CI pins 3.11 |
| Tag drift | Remote tag `build-2.3` may not equal `1d0676f` on all clones; this audit used commit hash from coordinator brief |
| PR #74 | Out of scope; not merged or modified |
| `.gitignore` `logs/` + `*.log` | New ignore rules; **no tracked log files** were removed (only local/CI output is affected) |