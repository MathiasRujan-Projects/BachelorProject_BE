import sys
sys.path.insert(0, '.')
from telemetry.lap_builder import connect
from telemetry.pit_loss import load_sessions, load_overrides

conn = connect()
with conn.cursor() as cur:
    cur.execute(
        "SELECT s.session_uid, t.name, s.first_seen_at, s.game_version, s.session_type, s.total_laps_configured "
        "FROM session s LEFT JOIN track t ON t.track_id=s.track_id ORDER BY s.first_seen_at"
    )
    rows = cur.fetchall()
    cur.execute("SELECT session_uid, count(*), count(DISTINCT vehicle_idx) FROM lap GROUP BY 1")
    laps = {int(a): (b, c) for a, b, c in cur.fetchall()}
    cur.execute("SELECT session_uid, count(*) FROM opponent_lap GROUP BY 1")
    opp = {int(a): b for a, b in cur.fetchall()}
    cur.execute("SELECT session_uid, count(*) FROM tyre_set GROUP BY 1")
    ts = {int(a): b for a, b in cur.fetchall()}
ov = load_overrides().get('sessions') or {}
print("overrides:", {k: v for k, v in list(ov.items())[:3]}, '... n=', len(ov))
for uid, track, fs, gv, st, tl in rows:
    print(uid, track, str(fs)[:19], 'gv', gv, 'ovr', ov.get(str(uid), {}).get('game_version'), 'type', st, 'laps_cfg', tl,
          'lap rows', laps.get(int(uid)), 'opp', opp.get(int(uid), 0), 'tyre_set', ts.get(int(uid), 0))
