"""
Isolated ns1 independent-validation pathway.

Freezes the ns1 algorithm and the development corpus, fits ns1-specific
pit-window calibrations in an isolated folder, and evaluates phase5_v2 vs
ns1 only on races recorded after the cutoff.

Does not promote ns1, does not write ``next_stint/active.json``, does not
change ``pit_window/active.json``, and does not modify live strategy.

CLI (from the Backend directory)::

    python -m telemetry.ns1_validation prepare
    python -m telemetry.ns1_validation status
    python -m telemetry.ns1_validation evaluate
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.next_stint import NS_CANDIDATE, NS_VERSION, models_dir as ns_models_dir
from telemetry.pit_window import Calibration, load_active
from telemetry.pit_window_study import (
    ENGINEER_MODELS,
    calibrate,
    common_earliest,
    evaluate_policy,
    prediction_errors,
)
from telemetry.strategy_benchmark import (
    call_trace,
    merge_traces,
    paired_extended,
    production_fingerprint,
    replay_path,
    sha256_file,
)
from telemetry.strategy_model import find_backend_dir, write_json

logger = logging.getLogger("telemetry.ns1_validation")

VALIDATION_NAME = "ns1_validation_2026-11-10"
BENCHMARK_NAME = "strategy_benchmark_2026-11-10"
BASELINE_KEY = "base"
CANDIDATE_KEY = "base_ns1"
BASELINE_IDENTITY = ENGINEER_MODELS[BASELINE_KEY]  # phase5_v2
CANDIDATE_IDENTITY = ENGINEER_MODELS[CANDIDATE_KEY]  # ns1
PROTOCOL = "locked_development"
SEVERE_REGRESSION_S = 15.0
BENCHMARK_COMMIT = "4224a7d3dcaca9ac1ae5c3d33f3965a7ff6bf5f1"

EXPLORATORY = {
    "source": f"models/phase6/{BENCHMARK_NAME}",
    "independent_confirmation": False,
    "matched_races": 5,
    "matched_stints": 10,
    "baseline_matched_calibrated_mean_regret_s": 6.63,
    "ns1_matched_calibrated_mean_regret_s": 4.81,
    "paired_mean_diff_s": -1.82,
    "slope_mae_v2_ms": 81.0,
    "slope_mae_ns1_ms": 57.3,
    "invalid_plans": 0,
    "note": (
        "Exploratory in-sample confirmation on the development corpus. "
        "Not an independent validation result. Do not retune ns1 against these numbers."
    ),
}


def validation_dir(root: Optional[Path] = None) -> Path:
    return (root or find_backend_dir()) / "models" / "phase6" / VALIDATION_NAME


def ns1_model_path(root: Optional[Path] = None) -> Path:
    return ns_models_dir() if root is None else (root / "models" / "phase6" / "next_stint") / "ns1" / "model.json"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def file_sha256(path: Path) -> Optional[str]:
    return sha256_file(path)


def load_ns1_model_json(root: Optional[Path] = None) -> dict[str, Any]:
    path = (root or find_backend_dir()) / "models" / "phase6" / "next_stint" / "ns1" / "model.json"
    return json.loads(path.read_text(encoding="utf-8"))


def algorithm_freeze(root: Optional[Path] = None) -> dict[str, Any]:
    """Exact ns1 prediction algorithm. Changing these constants is a new candidate."""
    base = root or find_backend_dir()
    model = load_ns1_model_json(base)
    return {
        "version": NS_VERSION,
        "candidate": NS_CANDIDATE,
        "engineer_model": CANDIDATE_IDENTITY,
        "curve": "log(slope_ms) = a + b * softness; slope = exp(.) * race_factor",
        "features": ["intercept", "softness"],
        "coef": list(model["coef"]),
        "ranges": list(model["ranges"]),
        "n0_laps": model["n0_laps"],
        "n_stints": model["n_stints"],
        "train_session_uids": list(model["train_session_uids"]),
        "softness_clip": "clip each feature to the trained range; no extrapolation",
        "fresh_pace": "unchanged phase5_v2 (fp1 not part of this candidate)",
        "wear": "unchanged phase5_v2",
        "model_json_sha256": file_sha256(base / "models" / "phase6" / "next_stint" / "ns1" / "model.json"),
        "next_stint_py_sha256": file_sha256(base / "telemetry" / "next_stint.py"),
        "strategy_sim_engineer_model_name": CANDIDATE_IDENTITY,
    }


def assert_candidate_unchanged(manifest: dict[str, Any], root: Optional[Path] = None) -> None:
    """Raise if ns1 parameters or algorithm files drifted from the freeze."""
    frozen = manifest["algorithm"]
    live = algorithm_freeze(root)
    if live["model_json_sha256"] != frozen["model_json_sha256"]:
        raise AssertionError("ns1 model.json hash does not match the frozen candidate")
    if live["next_stint_py_sha256"] != frozen["next_stint_py_sha256"]:
        raise AssertionError("telemetry/next_stint.py hash does not match the frozen candidate")
    if live["candidate"] != frozen["candidate"] or live["version"] != frozen["version"]:
        raise AssertionError("ns1 candidate/version changed")
    if live["coef"] != frozen["coef"] or live["n0_laps"] != frozen["n0_laps"]:
        raise AssertionError("ns1 coefficients changed; do not retune on development results")
    if live["engineer_model"] != CANDIDATE_IDENTITY:
        raise AssertionError(f"engineer identity must be {CANDIDATE_IDENTITY!r}")


def development_uids_from_artifacts(root: Optional[Path] = None) -> list[str]:
    base = root or find_backend_dir()
    uids: set[str] = set()
    bench = json.loads((base / "models" / "phase6" / BENCHMARK_NAME / "comparison.json").read_text(encoding="utf-8"))
    uids.update(str(u) for u in bench["dataset"]["replay_session_uids"])
    var = json.loads((base / "models" / "phase6" / BENCHMARK_NAME / "driver_variability.json").read_text(encoding="utf-8"))
    uids.update(str(s["session_uid"]) for s in var.get("stints") or [])
    model = load_ns1_model_json(base)
    uids.update(str(u) for u in model["train_session_uids"])
    ds = base / "models" / "phase6" / "next_stint" / "dataset.json"
    if ds.exists():
        rows = json.loads(ds.read_text(encoding="utf-8")).get("rows") or []
        uids.update(str(r["session_uid"]) for r in rows)
    return sorted(uids)


def split_sessions(
    sessions: Sequence[dict[str, Any]],
    development_uids: Sequence[str],
    cutoff_iso: Optional[str] = None,
) -> dict[str, Any]:
    """Validation sessions are those not in the frozen development set.

    If ``cutoff_iso`` is set, a session at or before the cutoff cannot be
    validation even if its uid was missing from the freeze (clock tie-break:
    cutoff is inclusive for development).
    """
    dev = {str(u) for u in development_uids}
    development, validation, ignored = [], [], []
    for s in sessions:
        uid = str(s["session_uid"])
        seen = s.get("first_seen_at")
        if uid in dev:
            development.append(s)
            continue
        if cutoff_iso and seen is not None and str(seen) <= cutoff_iso:
            ignored.append({**s, "reason": "first_seen_at at or before cutoff but uid not in freeze"})
            continue
        validation.append(s)
    return {
        "development": development,
        "validation": validation,
        "ignored": ignored,
        "n_development": len(development),
        "n_validation": len(validation),
    }


def sessions_from_db() -> list[dict[str, Any]]:
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import f1_26_races, load_sessions

    conn = connect()
    try:
        races = sorted(f1_26_races(load_sessions(conn)), key=lambda s: s.first_seen_at)
    finally:
        conn.close()
    out = []
    for s in races:
        seen = s.first_seen_at.isoformat() if s.first_seen_at is not None else None
        out.append(
            {
                "session_uid": str(s.session_uid),
                "track": s.track,
                "first_seen_at": seen,
                "session_type": s.session_type,
            }
        )
    return out


def assert_no_session_leak(train_uids: Sequence[str], eval_uids: Sequence[str]) -> None:
    overlap = set(map(str, train_uids)) & set(map(str, eval_uids))
    if overlap:
        raise AssertionError(f"evaluation sessions leaked into training: {sorted(overlap)}")


def assert_calibration_identity(cal: Calibration, expected: str) -> None:
    if cal.engineer_model != expected:
        raise AssertionError(
            f"calibration engineer_model={cal.engineer_model!r} does not match {expected!r}; "
            "never reuse the phase5_v2 file for ns1"
        )
    if expected == CANDIDATE_IDENTITY and cal.engineer_model in (None, BASELINE_IDENTITY, "ns1+fp1"):
        raise AssertionError("ns1 calibration identity is missing or mismatched")


def refuse_production_v1_for_ns1(cal: Optional[Calibration], active: Optional[Calibration]) -> None:
    if cal is None:
        return
    if cal.engineer_model != CANDIDATE_IDENTITY:
        raise AssertionError("ns1 path received a non-ns1 calibration")
    if active is not None and cal.version == active.version and active.engineer_model == BASELINE_IDENTITY:
        raise AssertionError("refusing to use the production phase5_v2 calibration for ns1")


def fit_locked_calibration(
    races: Sequence[dict[str, Any]],
    key: str,
    engineer_model: str,
    version: str,
) -> Calibration:
    cal = calibrate(races, key, "judge")
    cal.engineer_model = engineer_model
    cal.version = version
    return cal


def calibration_is_ready(cal: Optional[Calibration]) -> bool:
    return cal is not None and cal.box_threshold_ms is not None and cal.engineer_model in (
        BASELINE_IDENTITY,
        CANDIDATE_IDENTITY,
    )


def evaluate_locked(
    races: Sequence[dict[str, Any]],
    cal_baseline: Calibration,
    cal_ns1: Calibration,
) -> dict[str, Any]:
    """Matched locked-development calibrations. No cheapest-now fallback."""
    assert_calibration_identity(cal_baseline, BASELINE_IDENTITY)
    assert_calibration_identity(cal_ns1, CANDIDATE_IDENTITY)
    if not races:
        return {"available": False, "reason": "no validation races in the replay"}
    if not calibration_is_ready(cal_baseline) or not calibration_is_ready(cal_ns1):
        return {
            "available": False,
            "reason": "locked calibration missing a box threshold; matched-calibrated comparison is unavailable",
        }

    def cal_a(_r: dict[str, Any]) -> Calibration:
        return cal_baseline

    def cal_c(_r: dict[str, Any]) -> Calibration:
        return cal_ns1

    raw = {
        "A": evaluate_policy(races, cal_a, key=BASELINE_KEY),
        "C": evaluate_policy(races, cal_c, key=CANDIDATE_KEY),
    }
    earliest = common_earliest(list(raw.values()))
    policies = {}
    for vid, key, cal_for, identity in (
        ("A", BASELINE_KEY, cal_a, BASELINE_IDENTITY),
        ("C", CANDIDATE_KEY, cal_c, CANDIDATE_IDENTITY),
    ):
        res = evaluate_policy(races, cal_for, earliest, key, "judge")
        traces = call_trace(races, cal_for, key, "judge", hysteresis=True)
        packed = merge_traces(res, traces)
        packed["engineer_model"] = identity
        packed["policy"] = "locked_development_calibration"
        packed["calibration_version"] = cal_for(races[0]).version
        policies[vid] = packed
    try:
        pred_err = prediction_errors(races)
    except (KeyError, TypeError, ValueError):
        pred_err = {}
    return {
        "available": True,
        "protocol": PROTOCOL,
        "n_races": len(races),
        "n_stints": policies["A"]["n_stints"],
        "policies": policies,
        "paired_C_minus_A": paired_extended(policies["A"], policies["C"]),
        "prediction_errors": pred_err,
        "invalid_plans": {
            "A": policies["A"]["invalid_plans"],
            "C": policies["C"]["invalid_plans"],
        },
    }


def score_acceptance(result: dict[str, Any]) -> dict[str, Any]:
    """Apply pre-registered rules. Does not invent races."""
    safety = []
    stats = []
    if not result.get("available"):
        return {
            "available": False,
            "reason": result.get("reason"),
            "mandatory_safety": [],
            "statistical_evidence": [],
            "ready_to_promote": False,
        }
    a, c = result["policies"]["A"], result["policies"]["C"]
    paired = result["paired_C_minus_A"]
    slope = (result.get("prediction_errors") or {}).get("slope") or {}
    safety.append({"id": "no_invalid_plans", "pass": a["invalid_plans"] == 0 and c["invalid_plans"] == 0})
    safety.append({"id": "calibration_identity_ns1", "pass": c.get("engineer_model") == CANDIDATE_IDENTITY})
    safety.append({"id": "calibration_identity_baseline", "pass": a.get("engineer_model") == BASELINE_IDENTITY})
    safety.append({"id": "matched_stint_count", "pass": a["n_stints"] == c["n_stints"]})
    diffs = [
        y["regret_s"] - x["regret_s"]
        for x, y in zip(a["per_stint"], c["per_stint"])
        if x.get("regret_s") is not None and y.get("regret_s") is not None
    ]
    severe = [d for d in diffs if d > SEVERE_REGRESSION_S]
    v2_mae = (slope.get("phase5_v2") or {}).get("stint_mae_ms")
    ns_mae = (slope.get("ns1") or {}).get("stint_mae_ms")
    stats.append({"id": "slope_mae", "pass": ns_mae is not None and v2_mae is not None and ns_mae <= v2_mae, "ns1": ns_mae, "v2": v2_mae})
    stats.append({"id": "mean_regret", "pass": c["regret_mean_s"] < a["regret_mean_s"], "ns1": c["regret_mean_s"], "v2": a["regret_mean_s"]})
    stats.append({"id": "median_regret", "pass": c["regret_median_s"] < a["regret_median_s"], "ns1": c["regret_median_s"], "v2": a["regret_median_s"]})
    stats.append(
        {
            "id": "race_sign",
            "pass": paired.get("races_better", 0) >= paired.get("races_worse", 0),
            "better": paired.get("races_better"),
            "worse": paired.get("races_worse"),
        }
    )
    stats.append({"id": "severe_regression", "pass": len(severe) == 0, "n_severe": len(severe), "threshold_s": SEVERE_REGRESSION_S})
    stats.append(
        {
            "id": "p90_regret",
            "pass": c["regret_p90_s"] is not None and a["regret_p90_s"] is not None and c["regret_p90_s"] <= a["regret_p90_s"],
            "ns1": c["regret_p90_s"],
            "v2": a["regret_p90_s"],
        }
    )
    stats.append(
        {
            "id": "window_stability",
            "pass": (c.get("flicker_flips_total") or 0) <= (a.get("flicker_flips_total") or 0) + 2,
            "ns1_flips": c.get("flicker_flips_total"),
            "v2_flips": a.get("flicker_flips_total"),
        }
    )
    return {
        "available": True,
        "mandatory_safety": safety,
        "statistical_evidence": stats,
        "mandatory_all_pass": all(x["pass"] for x in safety),
        "statistical_all_pass": all(x["pass"] for x in stats),
        "ready_to_promote": False,
        "note": "Promotion is never automatic. All mandatory safety must pass; statistical rules are confirmatory.",
    }


def acceptance_criteria_payload() -> dict[str, Any]:
    return {
        "registered_utc": _utc(),
        "candidate": CANDIDATE_IDENTITY,
        "protocol": PROTOCOL,
        "not_tuned_on": (
            f"{BENCHMARK_NAME} matched 5-race result (mean Δ −1.82 s). Thresholds were chosen "
            "from pit-loss/window scale and safety, not by maximising that slice."
        ),
        "mandatory_safety": [
            {
                "id": "no_invalid_plans",
                "rule": "invalid_plans == 0 for baseline and ns1",
            },
            {
                "id": "calibration_identity",
                "rule": "ns1 calibration.engineer_model == 'ns1'; baseline == 'phase5_v2'",
            },
            {
                "id": "no_v1_reuse",
                "rule": "ns1 must not load models/phase6/pit_window/v1 or active.json",
            },
            {
                "id": "no_promotion",
                "rule": "next_stint/active.json stays absent; pit_window/active.json stays v1",
            },
            {
                "id": "no_session_leak",
                "rule": "validation session_uid not in ns1 or calibration train_session_uids",
            },
            {
                "id": "frozen_hash",
                "rule": "ns1 model.json and next_stint.py sha256 match the candidate manifest",
            },
            {
                "id": "matched_states",
                "rule": "baseline and ns1 scored on identical replay laps / stints",
            },
            {
                "id": "no_cheapest_now_mix",
                "rule": "matched-calibrated comparison is unavailable when the ns1 threshold is missing; no silent fallback",
            },
        ],
        "statistical_evidence": [
            {"id": "slope_mae", "rule": "ns1 next-stint slope MAE <= phase5_v2"},
            {"id": "mean_regret", "rule": "ns1 mean judge-priced regret < phase5_v2"},
            {"id": "median_regret", "rule": "ns1 median judge-priced regret < phase5_v2"},
            {"id": "race_sign", "rule": "races where ns1 is better >= races where it is worse (paired total regret)"},
            {
                "id": "severe_regression",
                "rule": f"no stint with ns1 − v2 judge regret > {SEVERE_REGRESSION_S:.0f} s",
            },
            {"id": "p90_regret", "rule": "ns1 p90 judge-priced regret <= phase5_v2"},
            {
                "id": "window_stability",
                "rule": "ns1 calibrated flicker_flips_total <= baseline + 2",
            },
        ],
        "minimum_to_run_procedure": {
            "new_f1_26_races_with_measured_dry_stop": 1,
            "locked_ns1_calibration_with_threshold": True,
            "locked_phase5_v2_calibration_with_threshold": True,
        },
        "preferred_to_interpret": {
            "new_measured_dry_transitions": 12,
            "new_circuits": 6,
            "new_races": 10,
            "note": "These counts do not guarantee statistical significance. They reduce the chance that one weekend dominates.",
        },
        "decision_rule": (
            "Mandatory safety must all pass. Mean and median regret plus no severe regression "
            "are required before considering promotion. This file is confirmatory, not a p-value test. "
            "Promotion remains a manual step."
        ),
        "judge_limitations": (
            "Judge-priced regret is a simulation metric using observed tyre OLS. It is not measured "
            "real-world race-time improvement."
        ),
    }


def protocol_markdown(manifest: dict[str, Any]) -> str:
    cutoff = (manifest.get("cutoff") or {}).get("first_seen_at_inclusive")
    return "\n".join(
        [
            "# ns1 independent validation protocol",
            "",
            "Candidate: **ns1** (`compound+race_current`), engineer_model `ns1`.",
            f"Benchmark freeze commit: `{BENCHMARK_COMMIT}`.",
            f"Primary protocol: **{PROTOCOL}**.",
            "",
            "## What is frozen",
            "",
            "- Prediction algorithm: log-slope vs softness, empirical-Bayes race factor, softness clip to train range.",
            "- Coefficients in `models/phase6/next_stint/ns1/model.json` (do not retune on development results).",
            "- Calibration *method*: isotonic delay-cost threshold + U(k) from `pit_window.fit_calibration`.",
            "- Development session list and temporal cutoff.",
            "",
            "## Temporal cutoff",
            "",
            f"- Inclusive development cutoff: `{cutoff}`.",
            "- Every F1 26 race whose `session_uid` is in the freeze is development.",
            "- A later-recorded race (new uid, first_seen_at after the cutoff) is validation.",
            "- Validation races are **not** added to ns1 fitting or pit-window calibration during the validation period.",
            "",
            "## Training rules",
            "",
            "- Phase 5 prior, ns1 curve, and both locked calibrations use **development races only**.",
            "- The evaluated validation session is never in `train_session_uids`.",
            "- Current-stint features at lap L use only that race's laps `<= L`.",
            "- Pit-loss profiles remain chronological (`first_seen_at` of the evaluated race).",
            "",
            "## Comparison",
            "",
            "- Baseline A: phase5_v2 future-stint model + locked development calibration (`engineer_model=phase5_v2`).",
            "- Candidate C: ns1 slope + locked development calibration (`engineer_model=ns1`).",
            "- Identical race states, compounds, pit loss, and judge.",
            "- The production v1 calibration is **not** used for ns1 and is not the validation baseline.",
            "- If the ns1 locked calibration has no threshold, the matched-calibrated comparison is **unavailable** (no cheapest-now mix-in).",
            "",
            "## Commands",
            "",
            "```",
            "python -m telemetry.ns1_validation prepare   # freeze + isolated development calibrations",
            "python -m telemetry.ns1_validation status    # list new races; no fabricated scores",
            "python -m telemetry.ns1_validation evaluate  # scores only races after the cutoff",
            "```",
            "",
            "Replay for new races is written under this folder, never to `models/phase6/pit_window/replay.json`.",
            "",
            "## Out of scope",
            "",
            "- Do not promote (`next_stint/active.json` must stay absent).",
            "- Do not change live Phase 5 strategy.",
            "- Safety-car / VSC stops stay on the separate SC path; they are not ns1 labels.",
            "",
        ]
    )


def data_collection_markdown() -> str:
    return "\n".join(
        [
            "# Recommended new F1 26 recordings for ns1 validation",
            "",
            "These are collection targets, not a promise of statistical significance.",
            "",
            "## Minimum to *run* the procedure",
            "",
            "- 1 new F1 26 race (game_version F1 26, race session).",
            "- At least one measured dry tyre stop (`pit_loss` status ok) with ≥4 clean laps on the next stint.",
            "- Locked ns1 and phase5_v2 calibrations that already have a box threshold (fitted on development).",
            "",
            "## Minimum to *interpret* the result",
            "",
            "- **6** new measured dry transitions across **≥4** circuits.",
            "- At least one compound-change stop and one same-compound stop if the weekend allows it.",
            "- Full race distance (typical 50–70 laps) so a 1- or 2-stop plan is actually available.",
            "",
            "## Preferred for stronger evidence",
            "",
            "- **10–12** new races, about **12–16** dry transitions (similar size to the current 16-stint replay).",
            "- **≥6** distinct circuits, preferably ones thin or absent in the pit-window replay:",
            "  Austria, Catalunya, Silverstone, Spa, Baku, Singapore, Melbourne, Texas, Madrid.",
            "- Compound coverage beyond C4: include C2 and C5; C1 if allocated. Do not expect C0/C6 unless the game issues them.",
            "- Mix one-stop and two-stop weekends; avoid only sprint-length run-ins.",
            "",
            "## Safety car / VSC / red flag",
            "",
            "- Record those sessions; they are useful for the separate SC/red-flag modules.",
            "- **Do not** fold SC/VSC in-laps into ns1 slope labels or the green pit-window judge.",
            "- Evaluate green-flag ns1 validation and SC strategy as different tests.",
            "",
            "## What not to do",
            "",
            "- Do not re-record the exploratory matched set (Montreal, Monaco, Monza, Hungaroring, Zandvoort) as a substitute for unseen circuits.",
            "- Do not retune ns1 coefficients after seeing the new races and then score the same races.",
            "",
        ]
    )


def write_protocol_files(directory: Path, manifest: dict[str, Any]) -> None:
    (directory / "protocol.md").write_text(protocol_markdown(manifest), encoding="utf-8")
    (directory / "acceptance_criteria.json").write_text(
        json.dumps(acceptance_criteria_payload(), indent=2), encoding="utf-8"
    )
    (directory / "data_collection.md").write_text(data_collection_markdown(), encoding="utf-8")
    (directory / "commands.md").write_text(
        "\n".join(
            [
                "# Reproducible ns1 validation commands",
                "",
                "From the Backend directory, on `feature/ml-improvements`:",
                "",
                "```",
                "python -m telemetry.ns1_validation prepare",
                "python -m telemetry.ns1_validation status",
                "python -m telemetry.ns1_validation evaluate",
                "```",
                "",
                "`evaluate` writes scores only for races after the frozen cutoff.",
                "If none exist it records `validation_ready: false` and does not invent metrics.",
                "",
                "Do not run `python -m telemetry.next_stint` write/promote.",
                "Do not run `python -m telemetry.pit_window_study promote`.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _assert_no_promotion(root: Path) -> None:
    ns_active = root / "models" / "phase6" / "next_stint" / "active.json"
    if ns_active.exists():
        raise RuntimeError("next_stint/active.json exists; ns1 validation must not promote")
    active = json.loads((root / "models" / "phase6" / "pit_window" / "active.json").read_text(encoding="utf-8"))
    if active.get("active") != "v1":
        raise RuntimeError(f"pit_window active is {active.get('active')!r}; expected v1")


def prepare(root: Optional[Path] = None, *, skip_db: bool = False) -> dict[str, Any]:
    """Freeze the candidate, fit isolated development calibrations, write protocol files."""
    root = root or find_backend_dir()
    before = production_fingerprint(root)
    _assert_no_promotion(root)
    out = validation_dir(root)
    out.mkdir(parents=True, exist_ok=True)
    (out / "dev_calibration").mkdir(exist_ok=True)

    algo = algorithm_freeze(root)
    artifact_uids = development_uids_from_artifacts(root)
    cutoff_iso = None
    db_sessions: list[dict[str, Any]] = []
    if not skip_db:
        db_sessions = sessions_from_db()
        # Every F1 26 race already stored is development. Later uids are validation.
        artifact_uids = sorted({s["session_uid"] for s in db_sessions} | set(artifact_uids))
        seen_at = [s["first_seen_at"] for s in db_sessions if s.get("first_seen_at")]
        cutoff_iso = max(seen_at) if seen_at else None

    replay = json.loads(replay_path(root).read_text(encoding="utf-8"))
    races = replay["races"]
    cal_a = fit_locked_calibration(races, BASELINE_KEY, BASELINE_IDENTITY, "locked_dev_phase5_v2")
    cal_c = fit_locked_calibration(races, CANDIDATE_KEY, CANDIDATE_IDENTITY, "locked_dev_ns1")
    if cal_c.engineer_model != CANDIDATE_IDENTITY:
        raise RuntimeError("ns1 isolated calibration identity is wrong")
    active = load_active()
    refuse_production_v1_for_ns1(cal_c, active)

    write_json(out / "dev_calibration" / "phase5_v2.json", cal_a.to_json())
    write_json(out / "dev_calibration" / "ns1.json", cal_c.to_json())

    ns1_ready = calibration_is_ready(cal_c)
    v2_ready = calibration_is_ready(cal_a)
    split = split_sessions(db_sessions, artifact_uids, cutoff_iso) if db_sessions else {
        "development": [],
        "validation": [],
        "ignored": [],
        "n_development": len(artifact_uids),
        "n_validation": 0,
    }

    manifest = {
        "created_utc": _utc(),
        "validation_name": VALIDATION_NAME,
        "benchmark_commit": BENCHMARK_COMMIT,
        "protocol": PROTOCOL,
        "candidate": CANDIDATE_IDENTITY,
        "baseline": BASELINE_IDENTITY,
        "algorithm": algo,
        "exploratory_development_result": EXPLORATORY,
        "cutoff": {
            "rule": "session_uid in frozen development set, or first_seen_at <= cutoff",
            "first_seen_at_inclusive": cutoff_iso,
            "development_session_uids": artifact_uids,
            "n_development_sessions": len(artifact_uids),
        },
        "locked_calibrations": {
            "directory": str(out / "dev_calibration"),
            "phase5_v2": {
                "engineer_model": cal_a.engineer_model,
                "version": cal_a.version,
                "box_threshold_ms": cal_a.box_threshold_ms,
                "ready": v2_ready,
                "n_train_sessions": len(cal_a.train_session_uids),
            },
            "ns1": {
                "engineer_model": cal_c.engineer_model,
                "version": cal_c.version,
                "box_threshold_ms": cal_c.box_threshold_ms,
                "ready": ns1_ready,
                "n_train_sessions": len(cal_c.train_session_uids),
            },
        },
        "promotion": {
            "attempted": False,
            "next_stint_active_exists": False,
            "pit_window_active": "v1",
        },
        "fp1_included": False,
    }
    write_json(out / "candidate_manifest.json", manifest)
    write_protocol_files(out, manifest)

    status = {
        "generated_utc": _utc(),
        "validation_ready": bool(ns1_ready and v2_ready and split["n_validation"] > 0),
        "locked_calibrations_ready": bool(ns1_ready and v2_ready),
        "n_validation_races": split["n_validation"],
        "validation_races": split["validation"],
        "reason": None
        if (ns1_ready and v2_ready and split["n_validation"] > 0)
        else (
            "no races after the development cutoff; do not fabricate validation scores"
            if split["n_validation"] == 0
            else "locked ns1 or phase5_v2 calibration has no box threshold"
        ),
        "candidate_ready_for_independent_validation": bool(ns1_ready and v2_ready),
        "independent_results_exist": False,
    }
    write_json(out / "status.json", status)
    after = production_fingerprint(root)
    if before != after:
        raise RuntimeError("production files changed during ns1 validation prepare")
    _assert_no_promotion(root)
    return {"manifest": manifest, "status": status, "directory": str(out)}


def load_manifest(root: Optional[Path] = None) -> dict[str, Any]:
    path = validation_dir(root) / "candidate_manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


def load_locked_calibrations(root: Optional[Path] = None) -> tuple[Calibration, Calibration]:
    d = validation_dir(root) / "dev_calibration"
    a = Calibration.from_json(json.loads((d / "phase5_v2.json").read_text(encoding="utf-8")))
    c = Calibration.from_json(json.loads((d / "ns1.json").read_text(encoding="utf-8")))
    assert_calibration_identity(a, BASELINE_IDENTITY)
    assert_calibration_identity(c, CANDIDATE_IDENTITY)
    return a, c


def status(root: Optional[Path] = None, *, skip_db: bool = False) -> dict[str, Any]:
    root = root or find_backend_dir()
    manifest = load_manifest(root)
    assert_candidate_unchanged(manifest, root)
    _assert_no_promotion(root)
    if skip_db:
        payload = {
            "generated_utc": _utc(),
            "validation_ready": False,
            "reason": "status --skip-db; database not queried",
            "n_validation_races": None,
            "independent_results_exist": False,
        }
        write_json(validation_dir(root) / "status.json", payload)
        return payload
    sessions = sessions_from_db()
    split = split_sessions(
        sessions,
        manifest["cutoff"]["development_session_uids"],
        manifest["cutoff"]["first_seen_at_inclusive"],
    )
    cal_a, cal_c = load_locked_calibrations(root)
    ready_cal = calibration_is_ready(cal_a) and calibration_is_ready(cal_c)
    payload = {
        "generated_utc": _utc(),
        "validation_ready": bool(ready_cal and split["n_validation"] > 0),
        "locked_calibrations_ready": ready_cal,
        "n_validation_races": split["n_validation"],
        "validation_races": split["validation"],
        "reason": None
        if (ready_cal and split["n_validation"] > 0)
        else (
            "no races after the development cutoff; do not fabricate validation scores"
            if split["n_validation"] == 0
            else "locked calibration is not ready"
        ),
        "candidate_ready_for_independent_validation": ready_cal,
        "independent_results_exist": False,
        "frozen_candidate_ok": True,
    }
    write_json(validation_dir(root) / "status.json", payload)
    return payload


def evaluate(root: Optional[Path] = None, *, skip_db: bool = False) -> dict[str, Any]:
    """Score only post-cutoff races. Writes no scores when none exist."""
    root = root or find_backend_dir()
    before = production_fingerprint(root)
    manifest = load_manifest(root)
    assert_candidate_unchanged(manifest, root)
    _assert_no_promotion(root)
    cal_a, cal_c = load_locked_calibrations(root)
    refuse_production_v1_for_ns1(cal_c, load_active())
    st = status(root, skip_db=skip_db)
    if not st.get("validation_ready"):
        payload = {
            "available": False,
            "reason": st.get("reason"),
            "n_validation_races": st.get("n_validation_races") or 0,
            "acceptance": score_acceptance({"available": False, "reason": st.get("reason")}),
        }
        write_json(validation_dir(root) / "evaluation.json", payload)
        if production_fingerprint(root) != before:
            raise RuntimeError("production files changed during ns1 evaluate")
        return payload

    # New races exist: replay them with development-only earlier history.
    from telemetry.early_stop_study import build_jobs
    from telemetry.pit_window_study import _replay

    jobs = build_jobs("v1")
    val_uids = {str(r["session_uid"]) for r in st["validation_races"]}
    dev_uids = {str(u) for u in manifest["cutoff"]["development_session_uids"]}
    val_jobs = []
    for job in jobs:
        if str(job["session_uid"]) not in val_uids:
            continue
        earlier = [s for s in job["earlier"] if str(s.session_uid) in dev_uids]
        job = dict(job)
        job["earlier"] = earlier
        job["earlier_uids"] = sorted(dev_uids)
        assert str(job["session_uid"]) not in dev_uids
        assert_no_session_leak(job["earlier_uids"], [str(job["session_uid"])])
        val_jobs.append(job)
    if not val_jobs:
        payload = {
            "available": False,
            "reason": "validation uids found in the database but not in pit-loss replay jobs (need measured dry stops)",
            "n_validation_races": len(val_uids),
        }
        write_json(validation_dir(root) / "evaluation.json", payload)
        return payload

    from telemetry.fresh_pace import CANDIDATES, fit_fresh_pace, load_transitions
    from telemetry.next_stint import NextStintModel, fit_next_stint
    from telemetry.race_state import snapshots_from_db

    rows = load_transitions()
    dev_snaps = [s for s in snapshots_from_db() if str(s.session_uid) in dev_uids]
    for job in val_jobs:
        job["fresh_rows"] = [t for t in rows if str(t["session_uid"]) in dev_uids]
        job["judge_alt_fp"] = fit_fresh_pace(job["fresh_rows"], **CANDIDATES["ols+huber"])
        ns_dev = fit_next_stint(dev_snaps)
        job["judge_alt_ns"] = ns_dev if ns_dev is not None else NextStintModel(
            **json.loads(((root / "models" / "phase6" / "next_stint" / "ns1" / "model.json")).read_text(encoding="utf-8"))
        )
        job["start_rule"] = "off"
    races = [_replay(job) for job in val_jobs]
    write_json(validation_dir(root) / "replay_validation.json", {"races": races, "protocol": PROTOCOL})
    eval_uids = [str(r["session_uid"]) for r in races]
    assert_no_session_leak(cal_c.train_session_uids, eval_uids)
    assert_no_session_leak(cal_a.train_session_uids, eval_uids)
    result = evaluate_locked(races, cal_a, cal_c)
    result["acceptance"] = score_acceptance(result)
    result["validation_session_uids"] = eval_uids
    write_json(validation_dir(root) / "evaluation.json", result)
    if production_fingerprint(root) != before:
        raise RuntimeError("production files changed during ns1 evaluate")
    _assert_no_promotion(root)
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Frozen ns1 independent validation (no promotion).")
    p.add_argument("cmd", choices=("prepare", "status", "evaluate"))
    p.add_argument("--skip-db", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    if args.cmd == "prepare":
        out = prepare(skip_db=args.skip_db)
        print(json.dumps({"directory": out["directory"], "status": out["status"]}, indent=2, default=str))
        return 0
    if args.cmd == "status":
        print(json.dumps(status(skip_db=args.skip_db), indent=2, default=str))
        return 0
    print(json.dumps(evaluate(skip_db=args.skip_db), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
