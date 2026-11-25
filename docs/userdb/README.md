# User database (phase 1)

Local SQLite file for **per-user race history** (Mathias in phase 1). This is separate from the ML/telemetry Postgres/MySQL stores.

## Enable on the Windows PC

In `Backend/.env` (or your launch script):

```env
F1_USERDB_ENABLED=1
F1_USERDB_USERNAME=mathias
```

Optional overrides:

```env
F1_USERDB_PATH=C:\path\to\f1_users.sqlite
F1_USERDB_PLAYER_HZ=20
F1_USERDB_OPPONENT_HZ=5
```

1. Seed the user once: `python scripts/seed_user_mathias.py`
2. Start the backend as usual (`main:app` on UDP 20777).

Default file location (gitignored):

`Backend/data/userdb/f1_users.sqlite`

WAL mode is enabled; keep a single API process writing.

## Defaults

`F1_USERDB_ENABLED` is **0** in cloud and CI. Turn it on only on the gaming PC after seeding.

To disable: `F1_USERDB_ENABLED=0` (or remove the variable). Delete the SQLite file anytime without affecting telemetry DBs.

## Disk size and retention

At the default **20 Hz player + 5 Hz opponents** (19 other cars), expect roughly **~340 MB per 45‑minute race** (~1.5–2 GB for five such races). Indexes are included in that estimate.

Phase 1 has **no retention or auto-delete**: every race you record stays in the file until you remove it manually. Plan disk space accordingly on the gaming PC SSD.