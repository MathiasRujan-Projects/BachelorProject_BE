"""
In-race vehicle setup advisor (F1 26).

The driver can change brake bias and on-throttle differential from the MFD
during a race. Front wing only changes at a pit stop. This module never writes
to the car.

Signals used (UDP channels the parser actually fills):

- driver_inputs: throttle, brake, steer, speed
- wheel (Motion Ex packet 13): slip_ratio, slip_angle  [RL, RR, FL, FR]
- car_setup: brake_bias, on_throttle_diff, front_wing
- tyre wear and front-wing damage, when the caller has them

No Motion Ex → no slip-based call. Ambiguous or sparse evidence → no call.
Recommendations require a persistent fraction of recent samples, a cooldown
between calls, and will not reverse the last change until the opposite
signal has shown twice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# UDP array order (RL, RR, FL, FR) — same as parser.TYRE_*.
RL, RR, FL, FR = 0, 1, 2, 3

MIN_SAMPLES = 30
SPIN_FRAC = 0.10
LOCK_FRAC = 0.08
UNDERSTEER_FRAC = 0.12
LOCK_AMBIGUOUS = 0.03
WEAR_GRIP_LIMIT_PCT = 40.0
WING_DAMAGE_SKIP_PCT = 15.0
MIN_LAPS_BETWEEN = 3
REVERSE_CONFIRM = 2

DIFF_MIN, DIFF_MAX, DIFF_STEP = 50, 100, 2
BIAS_MIN, BIAS_MAX, BIAS_STEP = 50, 70, 1
WING_MIN, WING_MAX, WING_STEP = 0, 50, 1

SPIN_THROTTLE = 0.55
SPIN_SPEED = (40.0, 220.0)
LOCK_BRAKE = 0.40
LOCK_SPEED = 60.0
SLIP_SPIN = 0.08
SLIP_LOCK = -0.08
STEER_UNDER = 0.25
SA_UNDER_GAP = 0.04


def _f(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x:  # NaN
        return None
    return x


def _i(v: Any) -> Optional[int]:
    x = _f(v)
    return None if x is None else int(round(x))


def classify_frame(
    throttle: float,
    brake: float,
    steer: float,
    speed: float,
    slip_ratio: list[float],
    slip_angle: Optional[list[float]],
) -> dict[str, bool]:
    """One UDP tick. Missing channels must be filled by the caller; this does not invent them."""
    rl, rr, fl, fr = slip_ratio[0], slip_ratio[1], slip_ratio[2], slip_ratio[3]
    spin = (
        throttle >= SPIN_THROTTLE
        and brake < 0.08
        and SPIN_SPEED[0] <= speed <= SPIN_SPEED[1]
        and (rl >= SLIP_SPIN or rr >= SLIP_SPIN)
    )
    braking = brake >= LOCK_BRAKE and throttle < 0.10 and speed >= LOCK_SPEED
    front_lock = braking and (fl <= SLIP_LOCK or fr <= SLIP_LOCK)
    rear_lock = braking and (rl <= SLIP_LOCK or rr <= SLIP_LOCK)
    understeer = False
    if slip_angle is not None and len(slip_angle) >= 4:
        front_sa = (abs(slip_angle[FL]) + abs(slip_angle[FR])) / 2.0
        rear_sa = (abs(slip_angle[RL]) + abs(slip_angle[RR])) / 2.0
        understeer = (
            abs(steer) >= STEER_UNDER
            and brake < 0.25
            and 60.0 <= speed <= 250.0
            and front_sa > rear_sa + SA_UNDER_GAP
        )
    return {
        "spin": spin,
        "front_lock": front_lock,
        "rear_lock": rear_lock,
        "understeer": understeer,
    }


def summarize(flags: list[dict[str, bool]]) -> dict[str, Any]:
    n = len(flags)
    if n == 0:
        return {"n": 0, "has_wheel": False}
    def frac(key: str) -> float:
        return sum(1 for f in flags if f.get(key)) / n
    return {
        "n": n,
        "has_wheel": True,
        "spin_frac": frac("spin"),
        "front_lock_frac": frac("front_lock"),
        "rear_lock_frac": frac("rear_lock"),
        "understeer_frac": frac("understeer"),
    }


def _quality(frac: float, threshold: float) -> str:
    if frac >= 1.5 * threshold:
        return "reliable"
    return "uncertain"


def _clamp_step(current: Optional[int], delta: int, lo: int, hi: int) -> tuple[Optional[int], Optional[int]]:
    if current is None:
        return None, None
    to = max(lo, min(hi, int(current) + int(delta)))
    if to == int(current):
        return int(current), None
    return int(current), to


def _skip_reason(
    spin: float,
    front_lock: float,
    rear_lock: float,
    under: float,
    *,
    pit_ok: bool,
    grip_limited: bool,
    wing_broken: bool,
) -> str:
    """Why no adjustment was produced. Thresholds are the advisor's existing ones."""
    notes: list[str] = []
    if spin >= SPIN_FRAC:
        notes.append("wheelspin met the bar but on-throttle differential is already at its limit")
    if max(front_lock, rear_lock) >= LOCK_FRAC and abs(rear_lock - front_lock) < LOCK_AMBIGUOUS:
        notes.append("braking lock is on both axles; bias direction is ambiguous")
    elif max(front_lock, rear_lock) >= LOCK_FRAC:
        notes.append("lock met the bar but brake bias is already at its limit")
    if under >= UNDERSTEER_FRAC:
        if not pit_ok:
            notes.append("understeer seen; front wing can only change at a pit stop")
        elif grip_limited:
            notes.append("understeer seen; tyre wear is high, so this is not called an aero issue")
        elif wing_broken:
            notes.append("understeer seen; front wing is damaged, so the angle is not the fix")
        else:
            notes.append("understeer met the bar but front wing is already at its limit")
    if notes:
        return "; ".join(notes)
    return (
        f"no persistent signal (spin {spin:.2f}/{SPIN_FRAC}, "
        f"front lock {front_lock:.2f}, rear lock {rear_lock:.2f}/{LOCK_FRAC}, "
        f"understeer {under:.2f}/{UNDERSTEER_FRAC})"
    )


def _line(control: str, delta: int, frm: Optional[int], to: Optional[int], why: str) -> str:
    names = {
        "on_throttle_diff": "On-throttle differential",
        "brake_bias": "Brake bias",
        "front_wing": "Front wing",
    }
    name = names[control]
    direction = "up" if delta > 0 else "down"
    step = abs(delta)
    if frm is not None and to is not None:
        return f"{name} {direction} {step} ({frm} → {to}). {why}"
    return f"{name} {direction} {step}. {why}"


@dataclass
class SetupAdvisor:
    """Stateful advisor: cooldown and anti-reversal live on the orchestrator."""

    last_control: Optional[str] = None
    last_delta: Optional[int] = None
    last_lap: Optional[int] = None
    reverse_strikes: int = 0
    session_uid: Any = field(default=None)
    last_trace: Optional[dict[str, Any]] = None
    _skip: Optional[str] = None

    def reset(self) -> None:
        self.last_control = None
        self.last_delta = None
        self.last_lap = None
        self.reverse_strikes = 0
        self.session_uid = None
        self.last_trace = None

    def recommend(
        self,
        telemetry: Optional[dict[str, Any]],
        *,
        lap: int,
        pit_this_lap: bool = False,
        box_this_lap: bool = False,
        tyre_wear: Optional[float] = None,
        wing_damage: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """One recommendation or None. Never mutates the car.

        ``last_trace`` says why this call was kept or skipped. It does not change the car.
        """
        if not isinstance(telemetry, dict):
            self.last_trace = {"skip": "no_telemetry"}
            return None
        uid = telemetry.get("session_uid")
        if uid != self.session_uid:
            self.reset()
            self.session_uid = uid
        evidence = telemetry.get("setup_evidence")
        if not isinstance(evidence, dict) or not evidence.get("has_wheel"):
            self.last_trace = {"skip": "no_wheel_slip", "evidence": evidence if isinstance(evidence, dict) else None}
            return None
        n = int(evidence.get("n") or 0)
        if n < MIN_SAMPLES:
            self.last_trace = {"skip": "too_few_samples", "n": n, "need": MIN_SAMPLES, "evidence": evidence}
            return None

        setup = telemetry.get("car_setup") if isinstance(telemetry.get("car_setup"), dict) else {}
        candidate = self._pick(
            evidence,
            setup,
            pit_ok=bool(pit_this_lap or box_this_lap),
            tyre_wear=_f(tyre_wear),
            wing_damage=_f(wing_damage),
        )
        if candidate is None:
            self.last_trace = {"skip": self._skip or "no_persistent_signal", "evidence": evidence}
            return None
        if not self._allow(candidate["control"], candidate["delta"], lap):
            cooled = self.last_lap is not None and int(lap) - int(self.last_lap) < MIN_LAPS_BETWEEN
            self.last_trace = {
                "skip": "cooldown" if cooled else "waiting_for_reverse_confirmation",
                "evidence": evidence,
                "would_have": candidate.get("line"),
            }
            return None
        self.last_control = candidate["control"]
        self.last_delta = candidate["delta"]
        self.last_lap = int(lap)
        self.reverse_strikes = 0
        self.last_trace = {"skip": None, "line": candidate.get("line"), "evidence": candidate.get("evidence")}
        return candidate

    def _allow(self, control: str, delta: int, lap: int) -> bool:
        if self.last_lap is not None and int(lap) - int(self.last_lap) < MIN_LAPS_BETWEEN:
            return False
        if self.last_control == control and self.last_delta is not None and self.last_delta * delta < 0:
            self.reverse_strikes += 1
            if self.reverse_strikes < REVERSE_CONFIRM:
                return False
        else:
            self.reverse_strikes = 0
        return True

    def _pick(
        self,
        evidence: dict[str, Any],
        setup: dict[str, Any],
        *,
        pit_ok: bool,
        tyre_wear: Optional[float],
        wing_damage: Optional[float],
    ) -> Optional[dict[str, Any]]:
        self._skip = None
        spin = float(evidence.get("spin_frac") or 0.0)
        front_lock = float(evidence.get("front_lock_frac") or 0.0)
        rear_lock = float(evidence.get("rear_lock_frac") or 0.0)
        under = float(evidence.get("understeer_frac") or 0.0)
        n = int(evidence.get("n") or 0)

        scored: list[tuple[float, dict[str, Any]]] = []

        if spin >= SPIN_FRAC:
            rec = self._diff_rec(setup, -DIFF_STEP, spin, n, "Persistent rear wheelspin on corner exit.")
            if rec:
                scored.append((spin, rec))

        lock_gap = rear_lock - front_lock
        if max(front_lock, rear_lock) >= LOCK_FRAC and abs(lock_gap) >= LOCK_AMBIGUOUS:
            if lock_gap > 0:
                rec = self._bias_rec(
                    setup, BIAS_STEP, rear_lock, n, "Rear locking under braking; move bias forward."
                )
            else:
                rec = self._bias_rec(
                    setup, -BIAS_STEP, front_lock, n, "Front locking under braking; move bias rearward."
                )
            if rec:
                scored.append((max(front_lock, rear_lock), rec))

        grip_limited = tyre_wear is not None and tyre_wear >= WEAR_GRIP_LIMIT_PCT
        wing_broken = wing_damage is not None and wing_damage >= WING_DAMAGE_SKIP_PCT
        if pit_ok and under >= UNDERSTEER_FRAC and not grip_limited and not wing_broken:
            rec = self._wing_rec(setup, WING_STEP, under, n, "Persistent mid-corner front slip (understeer).")
            if rec:
                scored.append((under, rec))

        if not scored:
            self._skip = _skip_reason(
                spin, front_lock, rear_lock, under, pit_ok=pit_ok, grip_limited=grip_limited, wing_broken=wing_broken
            )
            return None
        scored.sort(key=lambda kv: kv[0], reverse=True)
        return scored[0][1]

    def _diff_rec(
        self, setup: dict[str, Any], delta: int, frac: float, n: int, why: str
    ) -> Optional[dict[str, Any]]:
        current = _i(setup.get("on_throttle_diff"))
        frm, to = _clamp_step(current, delta, DIFF_MIN, DIFF_MAX)
        if current is not None and to is None:
            return None
        return self._pack("on_throttle_diff", delta, frm, to, why, frac, SPIN_FRAC, n)

    def _bias_rec(
        self, setup: dict[str, Any], delta: int, frac: float, n: int, why: str
    ) -> Optional[dict[str, Any]]:
        current = _i(setup.get("brake_bias"))
        frm, to = _clamp_step(current, delta, BIAS_MIN, BIAS_MAX)
        if current is not None and to is None:
            return None
        return self._pack("brake_bias", delta, frm, to, why, frac, LOCK_FRAC, n)

    def _wing_rec(
        self, setup: dict[str, Any], delta: int, frac: float, n: int, why: str
    ) -> Optional[dict[str, Any]]:
        current = _i(setup.get("front_wing"))
        frm, to = _clamp_step(current, delta, WING_MIN, WING_MAX)
        if current is not None and to is None:
            return None
        return self._pack("front_wing", delta, frm, to, why, frac, UNDERSTEER_FRAC, n)

    def _pack(
        self,
        control: str,
        delta: int,
        frm: Optional[int],
        to: Optional[int],
        why: str,
        frac: float,
        threshold: float,
        n: int,
    ) -> dict[str, Any]:
        quality = _quality(frac, threshold)
        line = _line(control, delta, frm, to, why)
        return {
            "action": f"{control}_{'up' if delta > 0 else 'down'}",
            "control": control,
            "delta": int(delta),
            "from_value": frm,
            "to_value": to,
            "reason": why,
            "line": line,
            "confidence": min(1.0, 0.35 + frac),
            "evidence_quality": quality,
            "evidence": {
                "fraction": round(frac, 3),
                "threshold": threshold,
                "n_samples": n,
                "quality": quality,
            },
        }
