# MASTER_ROADMAP

**Owner:** Project Director (Bachelor Project Manager bot)  
**Last synced:** 2026-11-15 09:00 Europe/Paris  
**Scope source:** [`/workspace/pm/requirements/SCOPE_ALIGNMENT_2026-11-14.md`](/workspace/pm/requirements/SCOPE_ALIGNMENT_2026-11-14.md) (D08) and [MASTER_REQUIREMENTS.md](MASTER_REQUIREMENTS.md).  
Frozen Build 1: BE [`feature/race-engineer-baseline`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline) `3ccef674` (tag `build-1`, includes #40, #50, #51); FE [`feature/race-engineer-ui-baseline`](https://github.com/Tiaszz-03/BachelorProject_FE/tree/feature/race-engineer-ui-baseline) `7d9bfc69` (tag `build-1`, includes FE #8). Isolated orchestrator/P6 branch: BE [`feature/v2-orchestrator`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/v2-orchestrator) `115cb27d`. PRs #70/#71/#73 on that branch feed **Build 2** (M-B2): a real test build on its own tag and clone, with `build-1` tags, the Build 1 baseline, and Mathias's local Backend left untouched. Do not merge this branch into the Build 1 baseline (D09). `main` on both repos last moved 12 Nov 2026, 01:44 Europe/Paris.

Hard deadline: **Friday 18 December 2026** — VIA submission. This date is fixed. All other academic dates below are **to confirm with Mathias/supervisor**.

## Focus (everything else is sequenced after M1)

Through 18 December the project still has two near-term primary outcomes, and M1 is not delayed for later features (SCOPE_ALIGNMENT §1, §8):

1. **A real conversational Race Engineer** — live voice pipeline (PTT → STT → V2 conversation grounded in telemetry/ML/Phase 5 → consistent ElevenLabs voice), **live-validated** in an EA F1 26 session.
2. **Both VIA reports** — Project Report and Process Report, drafted in parallel from now, using official guidelines recorded in [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md).

After that first live test, the **intended final product** also includes the D08 scope: native-engineer informational parity, intelligent V2 proactive radio (P6), communication-style personalization (four categories, working voice gender, working verbosity), a single launcher / `.env.example`, and a packaged Windows application (only after integration, live test, and stabilisation). Requirements are in [MASTER_REQUIREMENTS.md](MASTER_REQUIREMENTS.md).

V2 product intent and safety rules remain in `/workspace/v2/SPEC.md` and `/workspace/v2/VISION.md` (box only, not in the repo): the engineer must feel like a teammate in a Grand Prix; Phase 5 remains the sole authority for optional BOX/STAY_OUT calls (separate safety paths exist for mandatory, damage-repair and critical-tyre BOX); the LLM never invents telemetry or silently changes strategy. P6 improves existing proactive radio and must not replace that authority (SCOPE_ALIGNMENT §5).

## Owner milestone order (14 Nov 2026)

Order from SCOPE_ALIGNMENT §8, with **M-B2 as the critical path** for step 2 after Mathias's decision (15 Nov 09:05): Build 2 replaces the Build 1 session; Build 1 stays frozen as rollback/fallback. Steps 3–6 are **not** delayed for each other beyond step 2.

| Step | Owner intent | Roadmap mapping |
| --- | --- | --- |
| 1 | Integrate the conversational V2 pipeline | First half of **M1** — **done** 14 Nov 2026 (BE #40/#50/#51, FE #8, tags `build-1`) |
| 2 | First complete live F1 26 voice test | **M-B2** — critical path (target 22–25 Nov 2026). Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05). Build 1 remains rollback/fallback ([BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md)); M1b Build 1 session is not the primary live-test milestone. |
| 3 | Implement and verify missing native-engineer information capabilities | **WP-PAR** (research in parallel now; implementation after M1) |
| 4 | Complete essential proactive intelligence and personalization | **WP-P6** (highest functional priority after conversation) and **WP-PERS** |
| 5 | Stabilise the integrated software | Between post-M1 WPs and freeze / **M4** |
| 6 | Package the application | **WP-PKG**, only after live test + stabilisation |
| 7 | Complete final validation before 18 Dec | **M4** evidence + packaged-build check + **M7/M8** |

## Milestone table

| ID | Milestone | Target | Completion criteria | Status |
| --- | --- | --- | --- | --- |
| M1 | V2 live voice complete and live-tested | **22–25 Nov 2026** (Mathias may start as early as 16–18 Nov) | **M1a done:** conversational V2 pipeline is merged into both integration baselines and frozen as tags `build-1` (BE `3ccef674`, FE `7d9bfc69`). Rollback/fallback launch pack: [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md) (note: `docs/LIVE_TEST_BUILD1.md` at the tag predates #51). **M1b superseded** for the first in-game test by **M-B2** (Mathias, 15 Nov 09:05). Live-validation evidence comes from the Build 2 session; `docs/V2_LIVE_TEST.md` (or equivalent) records pass/fail, latency, and issues. **Do not delay the M-B2 live test to start WP-PERS, WP-LAUNCH, or WP-PKG, and do not merge the orchestrator into the frozen Build 1 baseline.** | M1a complete (Build 1 frozen). Live test blocked on M-B2 — not live-validated |
| M-B2 | Build 2: orchestrator + P6 where validated, separate tag and clone, first real in-game test of V2 | **Critical path.** After critical Build 1 fixes (when feedback arrives) and the live eval at `115cb27d`. Target 22–25 Nov 2026 (may start 16–18 Nov). **Build 2 replaces the Build 1 session** (Mathias, 15 Nov 09:05). Build 1 stays frozen as the rollback/fallback build. | A reproducible Build 2 on a **separate tag and clone**, with the orchestrator and P6 enabled where validated. Isolated `feature/v2-orchestrator` work (#70 → `c814cb8`, rollback `be56b5f`; #71 → `f76ce4a`, closed, contained; #73 → `115cb27d`, rollback `f76ce4a`) feeds this build. `build-1` tags, `feature/race-engineer-baseline`, and Mathias's local Backend stay untouched. | Planned — isolated code is Automated-tested at `115cb27d`; tag/clone not yet prepared; live-eval rerun at the tip is still pending |
| M2 | Feature freeze | **1 Dec 2026** (end of day; 2 Dec as hard limit), per Mathias's V2 vision/spec ("freeze Dec 1-2") and SCOPE_ALIGNMENT §8. Supersedes the earlier ~30 Nov estimate. | No new feature scope unless it is required for M1, for a D08 essential already on this roadmap, or for the reports. Open work is finished, deferred, or cut. **Reassessment checkpoint (proposed, not confirmed):** **26 Nov 2026**, after M1. The checkpoint is pending Development Lead estimates for the new work packages and Mathias's confirmation. If essential D08 functionality is not integrated and tested, the 1 Dec target should be reassessed rather than silently missed (SCOPE_ALIGNMENT §8). | Planned |
| M3 | Consolidate `feature/race-engineer-baseline` → `main` | Right after freeze (early Dec) | Integration branch merged to `main` with a **tagged rollback point**. Dependencies correct; required tests green; FE ui-baseline plan confirmed. | Planned (replaces the former “`main` is behind” risk) |
| M4 | Testing and evidence pack | Through freeze → **~7 Dec** | Evidence index complete enough for the reports: regression counts, replay notes, Phase 4/5 metrics write-up, Phase 5 live-validation record, live-test record, known gaps labelled honestly. | Planned (artefacts exist; write-up not started) |
| M5 | Project Report + Process Report full drafts | Start **now**; full drafts **~7 Dec 2026** | Drafts exist against official VIA guidelines. Gaps from [EVIDENCE_INDEX.md](EVIDENCE_INDEX.md) are either filled or explicitly scoped out. | Outline drafts v0.5 exist on the box (`/workspace/reports/`) and are paused pending Mathias's AI-writing policy decision. **No drafts in the repositories.** |
| M6 | Supervisor review buffer | After M5, before M7 — **to confirm with Mathias/supervisor** | Supervisor comments received and addressed, or the window is recorded as unused. Meeting dates **to confirm**. Status 14 Nov: no supervisor review date requested yet; action on Mathias to request one (target week of 7 Dec) and to take the questions in [SUPERVISOR_QUESTIONS.md](SUPERVISOR_QUESTIONS.md), including (a)–(e) under Open academic items below. | Planned |
| M7 | Submission package | **~15 Dec 2026** (3-day buffer before the 18th) | Final reports, code pointer (expected: tagged `main`), evidence, and any required hand-in format — **format to confirm with Mathias/supervisor**. | Planned |
| M8 | Submit | **18 Dec 2026** | Package handed in. | Planned |

No dates beyond the existing table and the proposed 26 Nov reassessment are invented. Durations for new work packages are **Effort: pending Development Lead estimate**.

## New and kept-visible work packages

D08 adds the following to this roadmap. None of them may start in a way that delays M1. Effort for each: **pending Development Lead estimate**.

| ID | Work package | Priority vs M1 | Requirements | Notes / dependencies |
| --- | --- | --- | --- | --- |
| WP-PAR | Native F1 26 informational parity | Research **in parallel now**. Implementation **after M1**. | FR-PARITY-01, FR-PARITY-02 | Matrix columns and Supported / Partially Supported / Unsupported / **Unavailable** classes are in MASTER_REQUIREMENTS. Older F1 titles are references only. Do not invent missing UDP (R21). Game control is **not** this WP (FR-CTRL, separately assessed). |
| WP-P6 | Intelligent V2 proactive radio | **Highest functional priority after** the working conversational pipeline. Isolated implementation is allowed *during* the Build 1 test (D09). Sequence after that: critical Build 1 fixes when feedback arrives, then the live eval at `115cb27d`, then Build 2 (M-B2). | FR-PRO-01 and P6 refinements of FR-PRO-02, 03, 04, 08 | Code is **Automated-tested** on isolated `feature/v2-orchestrator` `@115cb27d` (P6-1…P6-9, plus latency/multi-part/chunked-TTS PRs #70/#71/#73). Those PRs feed **Build 2** (M-B2), a real test build on its own tag and clone; `build-1` tags, the baseline, and Mathias's local Backend stay untouched. Feature flags default off. Must not replace Phase 5 authority (D01, R25). |
| WP-PERS | Personalization: four-category communication style, working voice gender, working verbosity | After M1; can run in parallel with WP-P6 once conversation is live-tested | FR-PERS-02, FR-PERS-03, FR-PERS-04 (uses FR-PERS-01 data) | Style only. Profile→strategy changes are FR-PERS-05 and need separate validation. Voice gender needs a second complete library (R22, D04). |
| WP-LAUNCH | Single Windows launcher and `.env.example` | **Parallel now**, non-audio; must not delay M1 | FR-APP-01 | Also document that `live_race_engineer` must run for Phase 5 radio. |
| WP-PKG | Packaged Windows `.exe` | **After** live test + stabilisation only | FR-APP-02 | Feasibility risk R23. If it threatens 18 Dec, present alternatives; do not drop silently. |
| WP-DB | Reliable database persistence | Parallel, non-audio; must not delay M1 (live test uses `F1_PG_ENABLED=0`) | FR-APP-03 | Kept visible (§7). Schema in git, failed-flush durability, retention (TECH_AUDIT L79). |
| WP-ERS | ERS monitoring and useful advice | After M1; kept visible | FR-STRAT-03, FR-PRO-04 | Raw `ers_store_pct` exists; no advice model (TECH_AUDIT L74). |
| WP-UC | Undercut / overcut in proactive radio | After M1; preferably with or immediately after WP-P6 | FR-STRAT-05, FR-STRAT-04 | Shadow + Q&A already exist. Radio wiring must stay informational and must not make Phase 8 an operational pit authority (D01). |
| WP-PRERACE | Pre-race strategy capabilities | Kept visible. V2 intro rides with M1 (`#40`). Operational Phase 10 is **not scheduled** without a further Mathias decision (conflicts with D01). | FR-STRAT-06, FR-APP-08 | Flag rather than silently promote Phase 10. |

## Dependency order

1. **Critical path to M-B2:** Prepare Build 2 on a separate tag and clone (orchestrator + P6 where validated) → critical Build 1 fixes when feedback arrives → live eval rerun at `115cb27d` → Mathias runs the live F1 26 voice test on **Build 2** (target 22–25 Nov; may start 16–18 Nov) → files results in `docs/V2_LIVE_TEST.md`. Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05); frozen `build-1` tags stay untouched ([BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md) is rollback/fallback only). Reports continue in parallel (M5).
2. **In parallel with M1, non-blocking:** WP-PAR *research* (matrix only); WP-LAUNCH; WP-DB; FR-CTRL-01 feasibility note; academic items.
3. **Next software sequence:** critical Build 1 fixes when feedback arrives; then the live eval rerun at `115cb27d`; then **Build 2** (M-B2) — a real test build on its own tag and clone, with the orchestrator and P6 enabled where validated. `build-1` tags, the baseline, and Mathias's local Backend stay untouched. Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05). Build 1 stays frozen as the rollback/fallback build. Later WP-P6 live wiring onto a non-frozen integration branch remains after that. WP-PAR *implementation* and WP-PERS in parallel as capacity allows; WP-ERS and WP-UC with or just after WP-P6 (they touch radio/advice). WP-PRERACE stays visible only; no operational Phase 10 without a new decision.
4. **Then:** stabilise the integrated software → **proposed 26 Nov freeze reassessment** (if M1 has run) → M2 freeze (1 Dec target, pending that reassessment) → M3 `main` tag → M4 evidence / M5 drafts.
5. **After stabilisation:** WP-PKG → final validation, including the packaged build if it exists, before 18 Dec (M7/M8).

```mermaid
flowchart TD
  M1int["M1a DONE 14 Nov: Build 1 tagged\nBE 3ccef674 / FE 7d9bfc69"]
  MB2["M-B2 CRITICAL PATH\nBuild 2 live F1 26 test\n22-25 Nov; replaces Build 1 session"]
  M1roll["M1b Build 1 session\nrollback/fallback only"]
  FIX["Critical Build 1 fixes\nwhen feedback arrives"]
  EVAL["Live eval rerun at 115cb27d"]
  PARr["WP-PAR research: parity matrix\nparallel now"]
  LAUNCH["WP-LAUNCH + WP-DB\nparallel, non-audio"]
  CTRL["FR-CTRL-01 feasibility\nseparately assessed"]
  P6["WP-P6 proactive radio\nhighest after conversation"]
  PAR["WP-PAR implement missing info answers"]
  PERS["WP-PERS style, voice gender, verbosity"]
  ERS["WP-ERS useful advice\nkept visible"]
  UC["WP-UC undercut/overcut in proactive radio\nkept visible; not Phase 5 authority"]
  PRERACE["WP-PRERACE kept visible\noperational Phase 10 needs a further decision"]
  STAB["Stabilise integrated software"]
  CKPT["Proposed freeze reassessment 26 Nov\npending DL estimates and Mathias confirmation"]
  M2["M2 Feature freeze 1 Dec target"]
  M3["M3 baseline to main with rollback tag"]
  PKG["WP-PKG Windows exe\nafter live test + stabilisation"]
  M4["M4 Evidence pack ~7 Dec"]
  M5["M5 Report drafts ~7 Dec\nparallel throughout"]
  M7["M7/M8 Package and submit by 18 Dec"]

  M1int --> FIX
  M1int -.-> M1roll
  PARr --> PAR
  FIX --> EVAL
  EVAL --> MB2
  MB2 --> P6
  MB2 --> PAR
  MB2 --> PERS
  MB2 --> ERS
  P6 --> UC
  P6 --> STAB
  PAR --> STAB
  PERS --> STAB
  ERS --> STAB
  UC --> STAB
  LAUNCH --> STAB
  MB2 --> CKPT
  STAB --> CKPT
  CKPT --> M2
  M2 --> M3
  STAB --> PKG
  M3 --> M4
  M5 --> M7
  M4 --> M7
  PKG --> M7
  PRERACE -.-> STAB
  CTRL -.-> M7
```

## Phases

**Now–25 Nov — Live voice test and report start.** M1a is done (Build 1 frozen 14 Nov). **M-B2 is the critical path:** prepare Build 2, then Mathias's live voice test on Build 2 (blocker: his time and PC setup). Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05); Build 1 stays frozen as rollback/fallback ([BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md)). Report outlines v0.5 exist on the box and are paused pending the AI-writing policy. Isolated orchestrator/P6 work may continue on `feature/v2-orchestrator` (D09) and feeds Build 2 (M-B2) on a **separate tag and clone**. It must not move the frozen `build-1` tags, merge into the Build 1 baseline, or touch Mathias's local environment. Sequence: critical Build 1 fixes when feedback arrives, then the live eval at `115cb27d`, then Build 2. WP-PAR research, WP-LAUNCH, and WP-DB may proceed only if they do not delay M-B2 or M5. **Do not start WP-PERS implementation or WP-PKG before the first complete live test. Do not merge orchestrator/P6 into the frozen Build 1 baseline.**

**26 Nov–~2 Dec — Reassess, freeze, consolidate, stabilize.** Proposed freeze reassessment on **26 Nov** after M1 (pending Development Lead estimates and Mathias's confirmation). Feature freeze remains **1 Dec** (2 Dec hard limit) unless that checkpoint changes it. Merge validated work to the integration branches, then to `main` with a rollback tag (M3). Post-M1 essential WPs (WP-P6, WP-PAR implementation, WP-PERS, visible ERS / undercut items) are in scope for this window only to the extent estimates show they can be integrated and tested without erasing gameplay-validation time (SCOPE_ALIGNMENT §8).

**Early Dec–7 Dec — Evidence and full drafts.** ML evaluation write-up from existing Phase 4/5 metrics and the tyre-degradation notebook; Phase 5 live-validation write-up; replay and CI evidence; live-test write-up. Full report drafts by ~7 Dec. WP-PKG may start only after stabilisation.

**8–15 Dec — Review, packaging, and polish.** Supervisor buffer (to confirm). Final wording, figures, evidence links, packaging if estimates allow, and the submission package by ~15 Dec.

**15–18 Dec — Submit.** Three-day buffer for format, printing/upload, and last corrections.

## Weekly plan

| Week | Dates | Priorities |
| --- | --- | --- |
| W1 | 14–21 Nov | **Done for M1a (14 Nov):** V2 stack merged (#40, FE #8, #50 launch kit, #51 forecast + V1 bridge); tags `build-1` frozen. Report outlines v0.5 drafted then paused. Isolated orchestrator/P6 built overnight 14–15 Nov on `feature/v2-orchestrator` `@115cb27d` and feeds Build 2 (M-B2). **Remaining this week:** prepare Build 2; **M-B2** live test may start 16–18 Nov. Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05); Build 1 is rollback/fallback only. |
| W2 | 22–28 Nov | **Live F1 26 voice test** if not already run (target 22–25 Nov); file live-test evidence; critical Build 1 fixes when feedback arrives; then the live eval at `115cb27d`; then prepare Build 2 (M-B2) on a separate tag and clone. Continue report drafting when reactivated. **Proposed 26 Nov freeze reassessment** after the first complete live test. Then sequence later WP-P6 live wiring / WP-PAR implementation / WP-PERS. |
| W3 | 29 Nov–5 Dec | Feature freeze (1 Dec target, subject to the 26 Nov checkpoint); consolidate baseline → `main` with rollback tag; stabilize; evidence pack (incl. ML and Phase 5 write-up). |
| W4 | 6–12 Dec | Full drafts ~7 Dec; supervisor review if scheduled; close evidence gaps that the reports still need; WP-PKG only if stabilisation is done. |
| W5 | 13–18 Dec | Polish; submission package ~15 Dec; submit 18 Dec. |

## What is no longer “secondary”

The previous version of this roadmap listed P5 (memory and driver proposals) and P6 (proactive radio) as backlog unless required for the live demo. **D08 changes that after M1:** P6 is now the highest functional priority once the conversational pipeline has been live-tested. Profile-adapted *communication*, working voice gender, and working verbosity are also in scope after M1. Confirmed driver proposals still must not change Phase 5 (VISION.md; TECH_AUDIT L62). Profile-based *strategy* changes remain separately assessed (FR-PERS-05).

Branch cleanup, FE analytics tests, and CI expansion remain useful and must still not displace M1 or M5. Game-control implementation is not scheduled (FR-CTRL).

## Open academic items (to confirm with Mathias/supervisor)

Supervisor meeting dates; any intermediate faculty checkpoints. 18 December 2026 remains the working submission target; it is **not** stated in the public via.dk curriculum documents retrieved on 2026-11-14 (see risk R18).

**Near-term — Mathias to confirm with the supervisor** (full list in [SUPERVISOR_QUESTIONS.md](SUPERVISOR_QUESTIONS.md)):

- (a) whether a head-of-programme exemption exists for this solo project (STE-2024 requires groups of 2–3 unless exempted);
- (b) the official hand-in date and channel;
- (c) what AI-use disclosure, if any, is required in the reports;
- (d) the Software Engineering specific formalities guidelines, including any page or character limits;
- (e) whether the Process Report is a separate assessed document (joint regulations §8.1 exam form 3 versus form 4).

Also ask whether formal UML is expected, whether appendices are allowed, and whether the EA UDP specification may be reproduced in an appendix.
