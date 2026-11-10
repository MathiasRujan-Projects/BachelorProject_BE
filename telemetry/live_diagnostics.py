"""
Live validation log for a real F1 26 race.

Two JSON Lines files, one object per line, under logs/live_validation/session_<uid>/:

- motion_ex.jsonl  packet 13 size, decoded slip, and whether the assumed offsets look right
- laps.jsonl       one record per completed lap, from values the engineer already computed

Nothing here refits a model or changes a threshold. Motion Ex samples are written on the
first packet, when the packet size or the offset check changes, and at most once every
30 seconds. Completed laps are written once each.

Enable with the default (F1_LIVE_DIAG=1) or --diagnose. F1_LIVE_DIAG=0 or --no-diagnose turns it off.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from telemetry.parser import (
    HEADER_FORMAT,
    PACKET_HEADER_SIZE,
    motion_ex_assumed_layout,
)

logger = logging.getLogger("telemetry.live_diagnostics")

SAMPLE_S = 30.0
# Wheel speed in the UDP spec is m/s. A moving F1 car sits well inside this band;
# suspension and slip do not (they are near zero).
_WHEEL_SPEED_LO = 5.0
_WHEEL_SPEED_HI = 120.0
_SLIP_ABS_OK = 1.5
_SLIP_ABS_REJECT = 5.0

LEGEND = {
    "telemetry": "measured on this lap or this race",
    "learned": "fitted on earlier F1 26 races, or the current stint's own slope",
    "assumption": "fixed constant, not fitted",
    "game_estimate": "the game's own number, shown and not used in the plan cost",
    "unavailable": "the value was not computed",
}


def diagnostics_enabled() -> bool:
    return os.getenv("F1_LIVE_DIAG", "1").strip().lower() not in ("0", "off", "false", "no")


def default_log_root() -> Path:
    return Path(__file__).resolve().parents[1] / "logs" / "live_validation"


def _finite(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return x


def _four(packet: bytes, abs_off: int) -> Optional[list[float]]:
    if abs_off < 0 or abs_off + 16 > len(packet):
        return None
    try:
        return [round(float(x), 5) for x in struct.unpack_from("<4f", packet, abs_off)]
    except struct.error:
        return None


def _header(packet: bytes) -> dict[str, Any]:
    if len(packet) < PACKET_HEADER_SIZE:
        return {}
    try:
        fmt, year, _maj, _min, _ver, pid, uid, sess_t, frame, _overall, player, _sec = struct.unpack_from(
            HEADER_FORMAT, packet, 0
        )
    except struct.error:
        return {}
    return {
        "packet_format": int(fmt),
        "game_year": int(year),
        "packet_id": int(pid),
        "session_uid": int(uid),
        "session_time_s": round(float(sess_t), 3),
        "frame": int(frame),
        "player_car_index": int(player),
    }


def _group_kind(vals: list[float]) -> str:
    if any(not math.isfinite(v) or abs(v) > 1e6 for v in vals):
        return "non_finite_or_huge"
    if all(_WHEEL_SPEED_LO <= v <= _WHEEL_SPEED_HI for v in vals):
        return "wheel_speed_like"
    if all(abs(v) <= _SLIP_ABS_OK for v in vals):
        return "slip_or_small"
    return "other"


def _offset_status(groups: list[dict[str, Any]], speed_rel: int) -> tuple[str, Optional[int]]:
    speed_like = [g for g in groups if g["kind"] == "wheel_speed_like"]
    if not speed_like:
        return "not_checked_car_not_moving_or_layout_unreadable", None
    if any(g["rel"] == speed_rel for g in speed_like):
        return "assumed_wheel_speed_offset_matches", speed_rel
    return "assumed_wheel_speed_offset_does_not_match", int(speed_like[0]["rel"])


def _slip_validity(slip_ratio: Optional[list[float]], slip_angle: Optional[list[float]], wheel: Optional[list[float]]) -> str:
    rows = [slip_ratio, slip_angle, wheel]
    if any(r is None for r in rows):
        return "short"
    flat = [v for row in rows if row is not None for v in row]
    if any(not math.isfinite(v) for v in flat):
        return "non_finite"
    if any(abs(v) > _SLIP_ABS_REJECT for v in (slip_ratio or [])) or any(abs(v) > _SLIP_ABS_REJECT for v in (slip_angle or [])):
        return "implausible"
    if wheel and any(v < -1 or v > 200 for v in wheel):
        return "implausible"
    if all(abs(v) < 0.05 for v in flat):
        return "stationary"
    return "plausible"


def inspect_motion_ex(packet: bytes, *, float_scan: bool = False) -> dict[str, Any]:
    """One packet 13. Decodes the parser's offsets and checks them against the bytes.

    The float scan labels 4-float groups. A group is wheel-speed-like only when every
    value is in the m/s band of a moving car. That is evidence about the offset, not a
    new parser.
    """
    layout = motion_ex_assumed_layout()
    header = _header(packet)
    payload = packet[PACKET_HEADER_SIZE:] if len(packet) >= PACKET_HEADER_SIZE else b""
    base = PACKET_HEADER_SIZE
    speed = _four(packet, base + int(layout["wheel_speed"]))
    slip_ratio = _four(packet, base + int(layout["slip_ratio"]))
    slip_angle = _four(packet, base + int(layout["slip_angle"]))
    groups: list[dict[str, Any]] = []
    step = 4
    end = min(len(payload), 256) - 15
    for rel in range(0, max(0, end), step):
        vals = _four(packet, base + rel)
        if vals is None:
            break
        groups.append({"rel": rel, "values": vals, "kind": _group_kind(vals)})
    offset_status, likely = _offset_status(groups, int(layout["wheel_speed"]))
    size = len(packet)
    published = int(layout["published_f1_26_bytes"])
    out: dict[str, Any] = {
        "kind": "motion_ex",
        "packet_bytes": size,
        "payload_bytes": len(payload),
        "published_f1_26_bytes": published,
        "size_status": "matches_published_f1_26_spec" if size == published else "differs_from_published_f1_26_spec",
        "parser_offsets_assumed": {
            "wheel_speed": layout["wheel_speed"],
            "slip_ratio": layout["slip_ratio"],
            "slip_angle": layout["slip_angle"],
        },
        "header": header,
        "slip_ratio": slip_ratio,
        "slip_angle": slip_angle,
        "wheel_speed": speed,
        "validity": _slip_validity(slip_ratio, slip_angle, speed) if size >= int(layout["min_packet_bytes"]) else "short",
        "offset_status": offset_status,
        "likely_wheel_speed_rel": likely,
        "layout_note": (
            "Decoded slip uses the offsets above. Trust them only when size_status matches "
            "the published 273-byte F1 26 packet and offset_status says the wheel-speed "
            "group is at that offset. Otherwise the slip numbers are from the wrong bytes."
        ),
    }
    if float_scan:
        out["float_groups"] = groups
        out["payload_hex_prefix"] = payload[:128].hex()
    return out


class JsonlLog:
    """Append-only JSON Lines. One meta line the first time a file is created."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()

    def append(self, session_uid: Any, filename: str, record: dict[str, Any]) -> Path:
        uid = "unknown" if session_uid in (None, "") else str(session_uid)
        folder = self.root / f"session_{uid}"
        line = json.dumps(record, default=str, separators=(",", ":"))
        with self._lock:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / filename
            new = not path.exists() or path.stat().st_size == 0
            with path.open("a", encoding="utf-8") as fh:
                if new:
                    meta = {"kind": "meta", "legend": LEGEND, "file": filename}
                    fh.write(json.dumps(meta, separators=(",", ":")) + "\n")
                fh.write(line + "\n")
        return path


class MotionExProbe:
    """Counts every packet 13. Writes a sample only when something changed or 30 s passed."""

    def __init__(
        self,
        log: Optional[JsonlLog] = None,
        *,
        sample_s: float = SAMPLE_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.log = log
        self.sample_s = float(sample_s)
        self.clock = clock
        self.session_uid: Any = None
        self.count = 0
        self.sizes: dict[int, int] = {}
        self.counts = {"plausible": 0, "implausible": 0, "short": 0, "stationary": 0, "non_finite": 0}
        self.last: dict[str, Any] = {}
        self._last_write_at: Optional[float] = None
        self._last_size: Optional[int] = None
        self._last_offset: Optional[str] = None
        self._seen_sizes: set[int] = set()

    def observe(self, packet: bytes) -> dict[str, Any]:
        header = _header(packet)
        uid = header.get("session_uid")
        if uid is not None and uid != self.session_uid:
            self.session_uid = uid
            self.count = 0
            self.sizes = {}
            self.counts = {k: 0 for k in self.counts}
            self._last_write_at = None
            self._last_size = None
            self._last_offset = None
            self._seen_sizes = set()
        size = len(packet)
        first_of_size = size not in self._seen_sizes
        detail = inspect_motion_ex(packet, float_scan=False)
        mismatch = "does_not_match" in str(detail.get("offset_status"))
        if first_of_size or mismatch:
            detail = inspect_motion_ex(packet, float_scan=True)
        self._seen_sizes.add(size)
        self.count += 1
        self.sizes[size] = self.sizes.get(size, 0) + 1
        validity = str(detail.get("validity") or "short")
        bucket = validity if validity in self.counts else "implausible"
        self.counts[bucket] = self.counts.get(bucket, 0) + 1
        self.last = detail
        now = self.clock()
        offset = str(detail.get("offset_status"))
        due = self._last_write_at is None or (now - self._last_write_at) >= self.sample_s
        size_changed = self._last_size is not None and size != self._last_size
        offset_broke = "does_not_match" in offset and "does_not_match" not in (self._last_offset or "")
        changed = size_changed or offset_broke
        if self.log is not None and (due or changed or first_of_size):
            row = dict(detail)
            row["packets_so_far"] = self.count
            row["validity_counts"] = dict(self.counts)
            row["size_counts"] = {str(k): v for k, v in self.sizes.items()}
            if not (first_of_size or mismatch):
                row.pop("float_groups", None)
                row.pop("payload_hex_prefix", None)
            try:
                self.log.append(uid if uid is not None else self.session_uid, "motion_ex.jsonl", row)
            except Exception:
                logger.exception("motion ex diagnostic write failed")
            self._last_write_at = now
            self._last_size = size
            self._last_offset = offset
            if first_of_size or changed:
                logger.info(
                    "motion ex bytes=%s validity=%s offset=%s size_status=%s",
                    size,
                    validity,
                    offset,
                    detail.get("size_status"),
                )
        return self.summary()

    def summary(self) -> dict[str, Any]:
        last = self.last or {}
        return {
            "packets": self.count,
            "last_packet_bytes": last.get("packet_bytes"),
            "published_f1_26_bytes": motion_ex_assumed_layout()["published_f1_26_bytes"],
            "size_status": last.get("size_status"),
            "size_counts": {str(k): v for k, v in self.sizes.items()},
            "parser_offsets_assumed": last.get("parser_offsets_assumed"),
            "last_slip_ratio": last.get("slip_ratio"),
            "last_slip_angle": last.get("slip_angle"),
            "last_wheel_speed": last.get("wheel_speed"),
            "last_validity": last.get("validity"),
            "offset_status": last.get("offset_status"),
            "likely_wheel_speed_rel": last.get("likely_wheel_speed_rel"),
            "validity_counts": dict(self.counts),
        }


def _round(v: Any, nd: int = 3) -> Optional[float]:
    x = _finite(v)
    return None if x is None else round(x, nd)


def build_lap_record(
    *,
    current: Any,
    decision: Optional[dict[str, Any]],
    strategy: Optional[dict[str, Any]],
    predictions: Any = None,
    strategy_state: Optional[dict[str, Any]] = None,
    forecast: Optional[dict[str, Any]] = None,
    setup_trace: Optional[dict[str, Any]] = None,
    telemetry: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """One completed lap. Uses only objects the live lap already produced."""
    decision = decision or {}
    strategy = strategy or {}
    preds = predictions
    next_wear = None if preds is None else getattr(preds, "next_wear_delta", None)
    if next_wear is None and isinstance(decision.get("predictions"), dict):
        next_wear = decision["predictions"].get("next_wear_delta")
    state = strategy_state or {}
    inputs = strategy.get("inputs") if isinstance(strategy.get("inputs"), dict) else {}
    pit = strategy.get("pit_loss") if isinstance(strategy.get("pit_loss"), dict) else {}
    stops = strategy.get("stops") if isinstance(strategy.get("stops"), list) else []
    next_compound = stops[0].get("compound_name") if stops and isinstance(stops[0], dict) else None
    window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else None
    tel = telemetry if isinstance(telemetry, dict) else {}
    setup = decision.get("setup") if isinstance(decision.get("setup"), dict) else None
    trace = setup_trace if isinstance(setup_trace, dict) else {}
    wear_obs = _round(getattr(current, "wear_delta_avg", None))
    slope = _round(state.get("slope_ms_per_lap"), 1) if isinstance(state, dict) else None
    wear_rate = _round(state.get("wear_rate_pct")) if isinstance(state, dict) else None
    box_vs = strategy.get("box_now_vs_stay_s")
    call = strategy.get("call")
    reason = strategy.get("call_reason")
    why_strategy = _why_strategy(strategy, inputs, pit)
    return {
        "kind": "lap",
        "session_uid": str(getattr(current, "session_uid", "")),
        "track": getattr(current, "track", None),
        "lap": getattr(current, "lap_number", None),
        "stint": {
            "id": getattr(current, "stint_id", None),
            "lap_in_stint": getattr(current, "lap_in_stint", None),
        },
        "compound": {
            "code": getattr(current, "compound_at_start", None),
            "tyre_age": getattr(current, "tyre_age_at_start", None),
        },
        "position": getattr(current, "end_position", None),
        "degradation": {
            "observed_wear_delta_pct": wear_obs,
            "observed_source": "telemetry" if wear_obs is not None else "unavailable",
            "phase4_next_wear_delta_pct": _round(next_wear),
            "phase4_source": "learned" if _finite(next_wear) is not None else "unavailable",
            "strategy_slope_ms_per_lap": slope,
            "strategy_wear_rate_pct_per_lap": wear_rate,
            "strategy_source": "learned" if slope is not None else "unavailable",
        },
        "pit_loss": {
            "seconds": None if pit.get("pit_loss_ms") is None else round(float(pit["pit_loss_ms"]) / 1000.0, 2),
            "source": pit.get("source"),
            "provenance": inputs.get("pit_loss") or ("unavailable" if not pit else "assumption"),
            "reliability": pit.get("reliability"),
            "n_stops": pit.get("n_stops"),
        },
        "strategy": {
            "available": bool(strategy.get("available")),
            "reason": strategy.get("reason"),
            "plan": strategy.get("plan"),
            "recommended_compound": next_compound,
            "box_this_lap": strategy.get("box_this_lap"),
            "box_now_vs_stay_s": box_vs,
            "call": call,
            "call_reason": reason,
            "pit_window": window,
            "target_lap": strategy.get("target_lap"),
            "box_threshold_s": strategy.get("box_threshold_s"),
            "box_threshold_source": strategy.get("box_threshold_source"),
            "delay_cost_s": strategy.get("delay_cost_s"),
            "rejoin": strategy.get("rejoin"),
            "inputs": inputs,
            "next_stint_model": strategy.get("next_stint_model"),
            "fresh_pace_model": strategy.get("fresh_pace_model"),
            "tyre_sets": strategy.get("tyre_sets"),
        },
        "decision": {
            "action": decision.get("action"),
            "reason": decision.get("reason"),
            "box_source": decision.get("box_source"),
            "confidence": decision.get("confidence"),
        },
        "setup": {
            "recommendation": setup,
            "skip": trace.get("skip"),
            "would_have": trace.get("would_have"),
            "evidence": (tel.get("setup_evidence") if isinstance(tel.get("setup_evidence"), dict) else None)
            or trace.get("evidence"),
        },
        "motion_ex": tel.get("motion_ex") if isinstance(tel.get("motion_ex"), dict) else None,
        "forecast": {
            "tyre_laps_to_cliff": None if not isinstance(forecast, dict) else forecast.get("tyre_laps_to_cliff"),
            "fuel_margin_laps": None if not isinstance(forecast, dict) else forecast.get("fuel_margin_laps"),
            "available": bool(isinstance(forecast, dict) and forecast.get("available")),
        },
        "why": {
            "decision": decision.get("reason"),
            "strategy": why_strategy,
            "setup": _why_setup(setup, trace),
            "inputs": inputs,
        },
    }


def _why_strategy(strategy: dict[str, Any], inputs: dict[str, Any], pit: dict[str, Any]) -> str:
    if not strategy.get("available"):
        return f"Strategy unavailable ({strategy.get('reason') or 'not loaded'}). The lap decision used the phase 4 fallback."
    bits = [f"call {strategy.get('call')} because {strategy.get('call_reason')}"]
    if strategy.get("box_now_vs_stay_s") is not None:
        bits.append(f"box now vs stay out {float(strategy['box_now_vs_stay_s']):+.1f} s")
    if strategy.get("box_threshold_s") is not None:
        bits.append(
            f"threshold {strategy.get('box_threshold_s')} s ({strategy.get('box_threshold_source')})"
        )
    if strategy.get("delay_cost_s") is not None:
        bits.append(f"staying out costs {strategy.get('delay_cost_s')} s")
    if pit.get("pit_loss_ms") is not None:
        bits.append(
            f"pit loss {float(pit['pit_loss_ms']) / 1000.0:.1f} s [{inputs.get('pit_loss') or pit.get('source')}]"
        )
    if inputs:
        bits.append("inputs " + ", ".join(f"{k}={v}" for k, v in inputs.items()))
    rejoin = strategy.get("rejoin") if isinstance(strategy.get("rejoin"), dict) else None
    if rejoin and rejoin.get("rejoin_expected") is not None:
        bits.append(f"rejoin P{int(rejoin['rejoin_expected'])} (reported, not in the plan cost)")
    return "; ".join(bits)


def _why_setup(setup: Optional[dict[str, Any]], trace: dict[str, Any]) -> str:
    if isinstance(setup, dict) and setup.get("line"):
        quality = setup.get("evidence_quality") or "uncertain"
        return f"{setup.get('line')} Evidence {quality}."
    skip = trace.get("skip")
    if skip:
        return f"No setup change: {skip}."
    return "No setup change."


def one_line(record: dict[str, Any]) -> str:
    """Single terminal line. The JSON file holds the full record."""
    st = record.get("stint") if isinstance(record.get("stint"), dict) else {}
    comp = record.get("compound") if isinstance(record.get("compound"), dict) else {}
    strat = record.get("strategy") if isinstance(record.get("strategy"), dict) else {}
    dec = record.get("decision") if isinstance(record.get("decision"), dict) else {}
    setup = record.get("setup") if isinstance(record.get("setup"), dict) else {}
    rec = setup.get("recommendation") if isinstance(setup.get("recommendation"), dict) else {}
    rejoin = strat.get("rejoin") if isinstance(strat.get("rejoin"), dict) else {}
    setup_bit = rec.get("control") or setup.get("skip") or "none"
    return (
        f"lap {record.get('lap')} stint {st.get('id')} lap_in_stint {st.get('lap_in_stint')} compound {comp.get('code')} "
        f"age {comp.get('tyre_age')} action {dec.get('action')} call {strat.get('call')} "
        f"reason {strat.get('call_reason')} box_vs_stay_s {strat.get('box_now_vs_stay_s')} "
        f"rejoin {rejoin.get('rejoin_expected')} setup {setup_bit}"
    )


def write_lap(log: JsonlLog, record: dict[str, Any]) -> None:
    log.append(record.get("session_uid"), "laps.jsonl", record)
    logger.info("diag %s", one_line(record))


def replay_recorded(
    *,
    session_uid: Optional[int] = None,
    out: Optional[Path] = None,
    from_lap: int = 8,
    max_laps: int = 3,
) -> Path:
    """Write lap diagnostics for a stored race. Does not fit new model files.

    Uses the same simulator the live engineer uses. Phase 4 predictions are left
    unavailable here so this check does not refit the ridge bundle.
    """
    from telemetry.lap_builder import connect
    from telemetry.pit_context import load_pit_context
    from telemetry.pit_loss import session_pit_loss
    from telemetry.pit_window import load_for_model
    from telemetry.race_state import snapshots_from_db
    from telemetry.strategy_model import fit_prior
    from telemetry.strategy_sim import (
        assumed_damage_cost,
        damage_for,
        engineer_model_name,
        session_total_laps,
    )

    snaps = snapshots_from_db()
    if not snaps:
        raise RuntimeError("no laps in the database")
    by: dict[int, list] = {}
    for s in snaps:
        by.setdefault(int(s.session_uid), []).append(s)
    uid = int(session_uid) if session_uid is not None else max(by, key=lambda k: len(by[k]))
    race = sorted(by.get(uid) or [], key=lambda s: s.lap_number)
    if not race:
        raise RuntimeError(f"session {uid} has no laps")
    prior = fit_prior([s for s in snaps if int(s.session_uid) != uid])
    total = session_total_laps(uid) or max(s.lap_number for s in race)
    try:
        pit = session_pit_loss(uid)
    except Exception:
        logger.exception("pit loss lookup failed during replay")
        pit = None
    window = load_for_model(engineer_model_name(None, None))
    damage = damage_for(assumed_damage_cost(), 0.0)
    chosen = [s for s in race if s.lap_time_ms is not None and s.lap_number >= int(from_lap)][: int(max_laps)]
    if not chosen:
        chosen = [s for s in race if s.lap_time_ms is not None][: int(max_laps)]
    log = JsonlLog(out or default_log_root())
    conn = connect()
    session_type = None
    track_id = None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT session_type, track_id FROM session WHERE session_uid = %s",
                (uid,),
            )
            meta = cur.fetchone()
        if meta:
            session_type = meta[0]
            track_id = meta[1]
    except Exception:
        logger.exception("session rule lookup failed during replay")
    try:
        for current in chosen:
            hist = [s for s in race if s.lap_number <= current.lap_number]
            try:
                ctx = load_pit_context(conn, uid, int(current.vehicle_idx), int(current.lap_number))
            except Exception:
                logger.exception("pit context unavailable for lap %s", current.lap_number)
                ctx = None
            _replay_one(
                log, current, hist, prior, total, pit, window, damage, ctx,
                session_type=session_type, track_id=track_id,
            )
    finally:
        conn.close()
    return log.root / f"session_{uid}" / "laps.jsonl"


def _replay_one(
    log, current, hist, prior, total, pit, window, damage, ctx,
    session_type=None, track_id=None,
) -> None:
    from telemetry.decision_engine import Predictions, decide
    from telemetry.ml_models import extract_features
    from telemetry.race_state import build_race_state
    from telemetry.strategy_model import forecast
    from telemetry.strategy_sim import brief_forecast, brief_strategy, simulate

    state = build_race_state(current, hist)
    features = extract_features(current, hist)
    fc = brief_forecast(forecast(current, hist, prior, total_laps=total), total)
    sim = simulate(
        current,
        hist,
        prior,
        total_laps=int(total),
        damage=damage,
        pit_loss=pit,
        pit_context=ctx,
        window_calibration=window,
        session_type=session_type,
        track_id=track_id,
        weather=getattr(current, "weather", None),
    )
    strategy = brief_strategy(sim)
    decision = decide(
        state=state,
        current=current,
        features=features,
        predictions=Predictions(),
        strategy=strategy,
        forecast=fc,
        total_laps=int(total) if total else None,
        history=hist,
    )
    record = build_lap_record(
        current=current,
        decision=decision,
        strategy=strategy,
        predictions=Predictions(),
        strategy_state=sim.get("state") if isinstance(sim, dict) else None,
        forecast=fc,
    )
    write_lap(log, record)


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    p = argparse.ArgumentParser(description="Write lap diagnostics for a stored F1 26 race.")
    p.add_argument("--session-uid", type=int, default=None)
    p.add_argument("--from-lap", type=int, default=8)
    p.add_argument("--max-laps", type=int, default=3)
    p.add_argument("--out", type=str, default=None)
    args = p.parse_args(argv)
    path = replay_recorded(
        session_uid=args.session_uid,
        out=Path(args.out) if args.out else None,
        from_lap=args.from_lap,
        max_laps=args.max_laps,
    )
    logger.info("wrote %s", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
