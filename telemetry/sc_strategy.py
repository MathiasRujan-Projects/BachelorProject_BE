"""
Box or stay out under a safety car / virtual safety car.

``decide()`` refuses a safety-car lap (not green). This module is the separate path for it.
It runs the PHASE 5 simulator at the last completed lap with the cost of a stop *made while
the period runs* reduced, and it does that for a low, a central and a high estimate of the
saving. It calls BOX when the central estimate gains and none loses more than ``MAX_LOSS_MS``,
STAY_OUT when none gains, and otherwise says there is no clear call.

What is assumed, and where it comes from
----------------------------------------
``STOP_FACTORS`` is the fraction of the green-flag pit loss that a stop under the period
costs. They are measured on **real F1 races** (2023-2025, OpenF1, see ``real_pit_cost``), not
on this project's data:

* only a handful of stops under a full safety car exist in the database and none under a VSC
  (``pit_loss.py`` excludes them, since its reference is green pace);
* the ranges are wide because real stops vary a lot (traffic, where in the lap the period starts).

``decide_under_track_status`` returns ``assumption: True`` until ``factors_measured`` says the
factors come from this project's own recorded stops.

Not modelled (the output says so in ``limits``)
----------------------------------------------
* Track position in the call. Under a safety car the field closes up, so what a stop really
  costs is places, not seconds. The call is made on seconds. When the live gaps of the field
  are given (``cars``), the decision carries a rejoin range from ``track_position`` and the
  radio says it after "Box, box."; it assumes nobody else stops.
* How long the period lasts. Only the stop on ``box_lap`` .. ``box_lap + cheap_laps - 1`` is
  priced cheap (default: this lap only). Later stops pay the full green pit loss.
* Whether the pit entry is still ahead. The stop is priced as if it can be made this lap.
* Wear and fuel on the slow laps themselves: every lap is charged at green pace.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.strategy_model import StrategyPrior
from telemetry.strategy_sim import PIT_LOSS_MS, plan_text, simulate
from telemetry.race_state import LapSnapshot
from telemetry.track_position import Car, estimate_rejoin, rejoin_line

logger = logging.getLogger("telemetry.sc_strategy")

SC_STRATEGY_VERSION = "sc_v1"

PERIOD_SC = "sc"
PERIOD_VSC = "vsc"
SCENARIOS: tuple[str, ...] = ("low", "central", "high")

# Fraction of the green pit loss paid by a stop made while the period is running.
# "low" is the biggest saving. Measured on real F1 2023-2025 (OpenF1, ``real_pit_cost``,
# models/real_pit_cost/real_f1_pit_cost.json): quartiles of the stop cost over the green cost of
# the same circuit. SC 0.48 / 0.71 / 1.09 (n=48), VSC 0.59 / 0.91 / 1.10 (n=18). The highs are
# capped at 1.0 (a stop that costs as much as under green: no saving). Real F1, not this game.
STOP_FACTORS: dict[str, dict[str, float]] = {
    PERIOD_SC: {"low": 0.50, "central": 0.70, "high": 1.00},
    PERIOD_VSC: {"low": 0.60, "central": 0.85, "high": 1.00},
}

# Laps, starting at the lap being driven, whose stop is priced as under the period.
CHEAP_LAPS = 1
# A scenario must beat staying out by at least this much to count as a gain.
MIN_GAIN_MS = 1500.0
# BOX needs the central estimate to gain, and no estimate to lose more than this against staying
# out. The worst estimate (a stop that saves nothing under the period) makes boxing now and
# boxing later cost the same, so it must not demand a gain of its own.
MAX_LOSS_MS = 1000.0

BOX = "BOX"
STAY_OUT = "STAY_OUT"
STAND_BY = "STAND_BY"

LIMIT_SECONDS_ONLY = "seconds only: places gained or lost by the field closing up are not modelled"
LIMIT_PLACES = (
    "the call is made on seconds; the rejoin range assumes nobody else stops "
    "(if the whole field stops too, no place is lost)"
)

LIMITS: tuple[str, ...] = (
    "stop cost under the period is measured on real F1 (2023-2025), not on this game's data",
    LIMIT_SECONDS_ONLY,
    "only the stop on the lap being driven is priced cheap",
    "pit entry position on the lap is not checked",
)

_EVENT_PERIOD = {"sc_deployed": PERIOD_SC, "vsc_deployed": PERIOD_VSC}


def period_for_event(kind: str) -> Optional[str]:
    """``sc`` or ``vsc`` for a deployment event, else None."""
    return _EVENT_PERIOD.get(str(kind))


def stop_cost_for_lap(
    green_ms: float, factor: float, first_lap: int, cheap_laps: int = CHEAP_LAPS
) -> Callable[[int], float]:
    """Stop lap -> cost in ms. Cheap on ``first_lap`` .. ``first_lap + cheap_laps - 1``."""
    last = first_lap + max(1, int(cheap_laps)) - 1
    cheap = float(green_ms) * float(factor)

    def cost(lap: int) -> float:
        return cheap if first_lap <= int(lap) <= last else float(green_ms)

    return cost


def unavailable(period: Optional[str], reason: str, **extra: Any) -> dict[str, Any]:
    """A decision that could not be made. The radio says "Strategy unavailable."."""
    out = {
        "available": False,
        "version": SC_STRATEGY_VERSION,
        "period": period,
        "action": STAND_BY,
        "reason": reason,
        "scenarios": [],
        "limits": list(LIMITS),
    }
    out.update(extra)
    return out


def _gap_ms(sim: Mapping[str, Any]) -> Optional[float]:
    """box_now - stay_out in ms. Negative = boxing is cheaper. None = neither plan exists."""
    box_plan, stay_plan = sim.get("best_if_box_now"), sim.get("best_if_stay_out")
    if box_plan is None and stay_plan is None:
        return None
    if box_plan is None:
        return float("inf")
    if stay_plan is None:
        return float("-inf")
    return float(sim["box_now_vs_stay_ms"])


def _seconds(ms: float) -> Optional[float]:
    if ms in (float("inf"), float("-inf")):
        return None
    return round(ms / 1000.0, 1)


def decide_under_track_status(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    period: str,
    box_lap: int,
    total_laps: Optional[int],
    pit_loss: Optional[dict[str, Any]] = None,
    factors: Optional[Mapping[str, Mapping[str, float]]] = None,
    factors_measured: bool = False,
    cheap_laps: int = CHEAP_LAPS,
    min_gain_ms: float = MIN_GAIN_MS,
    max_loss_ms: float = MAX_LOSS_MS,
    cars: Optional[Sequence[Car]] = None,
    player_index: Optional[int] = None,
    **sim_kwargs: Any,
) -> dict[str, Any]:
    """Box, stay out or stand by for the lap ``box_lap``, from the state at the end of ``current``.

    ``history`` must not contain laps after ``current``. ``sim_kwargs`` go to ``simulate``
    (damage, wing_by_lap, pit_context, next_stint, fresh_pace, compounds, max_stops).
    The green-flag pit-window calibration is never used here.
    """
    table = factors or STOP_FACTORS
    if period not in table:
        return unavailable(period, f"unknown period {period}")
    if total_laps is None or int(total_laps) <= 0:
        return unavailable(period, "total laps unknown")
    if int(box_lap) != current.lap_number + 1:
        return unavailable(
            period,
            f"lap data is behind (last completed {current.lap_number}, now on {int(box_lap)})",
        )
    sim_kwargs.pop("window_calibration", None)
    sim_kwargs.pop("pit_loss_for_lap", None)
    green_ms = float((pit_loss or {}).get("pit_loss_ms") or PIT_LOSS_MS)

    scenarios: list[dict[str, Any]] = []
    gaps: list[float] = []
    box_stops: list[dict[str, Any]] = []
    for name in SCENARIOS:
        factor = float(table[period][name])
        sim = simulate(
            current,
            history,
            prior,
            total_laps=int(total_laps),
            pit_loss=pit_loss,
            window_calibration=None,
            pit_loss_for_lap=stop_cost_for_lap(green_ms, factor, int(box_lap), cheap_laps),
            **sim_kwargs,
        )
        if not sim.get("available"):
            return unavailable(period, str(sim.get("reason") or "no plan"))
        if sim.get("provisional"):
            return unavailable(period, "provisional pace model (insufficient clean laps)")
        gap = _gap_ms(sim)
        if gap is None:
            return unavailable(period, "no feasible plan")
        gaps.append(gap)
        box_plan = sim.get("best_if_box_now")
        if box_plan and box_plan.get("stops"):
            box_stops.append(box_plan["stops"][0])
        scenarios.append(
            {
                "name": name,
                "factor": factor,
                "stop_cost_s": round(green_ms * factor / 1000.0, 1),
                "box_now_vs_stay_s": _seconds(gap),
                "box_plan": plan_text(box_plan),
                "stay_plan": plan_text(sim.get("best_if_stay_out")),
            }
        )

    gain_ok = [g <= -float(min_gain_ms) for g in gaps]
    central_gap = gaps[SCENARIOS.index("central")]
    worst_gap = max(gaps)
    if gain_ok[SCENARIOS.index("central")] and worst_gap <= float(max_loss_ms):
        action = BOX
        saving = "any" if central_gap == float("-inf") else f"{abs(central_gap) / 1000.0:.1f}s"
        reason = (
            f"box now beats staying out by {saving} in the central estimate "
            f"and loses at most {max(0.0, worst_gap) / 1000.0:.1f}s in the worst"
        )
    elif not any(gain_ok):
        action = STAY_OUT
        reason = "no estimate shows a gain worth a stop now"
    else:
        action = STAND_BY
        reason = "estimates disagree on boxing now"

    compound = None
    if action == BOX and box_stops:
        central = box_stops[min(len(box_stops) - 1, SCENARIOS.index("central"))]
        compound = central.get("compound_name")
    positions = None
    if cars is not None and player_index is not None:
        central_cost_s = green_ms * float(table[period]["central"]) / 1000.0
        positions = estimate_rejoin(cars, int(player_index), central_cost_s, period=period)
    limits = list(LIMITS)
    if positions is not None:
        limits[limits.index(LIMIT_SECONDS_ONLY)] = LIMIT_PLACES
    return {
        "available": True,
        "version": SC_STRATEGY_VERSION,
        "period": period,
        "box_lap": int(box_lap),
        "action": action,
        "reason": reason,
        "compound": compound,
        "min_gain_s": round(float(min_gain_ms) / 1000.0, 1),
        "green_pit_loss_s": round(green_ms / 1000.0, 1),
        "cheap_laps": int(cheap_laps),
        "assumption": not factors_measured,
        "scenarios": scenarios,
        "positions": positions,
        "limits": limits,
    }


def decision_line(decision: Mapping[str, Any]) -> str:
    """Radio line for a decision. Wording follows race_engineer_prompt.txt."""
    if not decision.get("available"):
        return "Strategy unavailable."
    if decision.get("period") == "red":
        from telemetry.red_flag_strategy import red_line

        return red_line(decision)
    action = decision.get("action")
    if action == BOX:
        compound = decision.get("compound")
        line = f"Box, box. {compound}." if compound else "Box, box."
        rejoin = rejoin_line(decision.get("positions"))
        return f"{line} {rejoin}" if rejoin else line
    if action == STAY_OUT:
        return "Stay out, stay out."
    return "No clear call."


def brief_decision(decision: Mapping[str, Any]) -> dict[str, Any]:
    """Compact form for the race brief. Same keys the radio answers read from ``strategy``."""
    if not decision.get("available"):
        return {"available": False, "reason": decision.get("reason"), "track": True}
    if decision.get("period") == "red":
        compound = decision.get("compound")
        return {
            "available": True,
            "track": True,
            "period": "red",
            "box_this_lap": True,
            "call": decision.get("action"),
            "call_reason": decision.get("reason"),
            "callout": decision_line(decision),
            "plan": f"fit {compound}" if compound else None,
            "if_box_now": f"fit {compound}" if compound else None,
            "red": decision.get("red"),
            "assumption": True,
            "limits": decision.get("limits"),
        }
    action = decision.get("action")
    scenarios = decision.get("scenarios") or []
    central = next((s for s in scenarios if s.get("name") == "central"), scenarios[0] if scenarios else {})
    return {
        "available": True,
        "track": True,
        "period": decision.get("period"),
        "box_this_lap": action == BOX,
        "call": action,
        "call_reason": decision.get("reason"),
        "callout": decision_line(decision),
        "plan": central.get("box_plan") if action == BOX else central.get("stay_plan"),
        "if_box_now": central.get("box_plan"),
        "box_now_vs_stay_s": central.get("box_now_vs_stay_s"),
        "positions": decision.get("positions"),
        "scenarios": scenarios,
        "assumption": bool(decision.get("assumption")),
        "limits": decision.get("limits"),
    }
