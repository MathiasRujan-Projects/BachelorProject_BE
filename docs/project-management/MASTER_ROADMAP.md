# MASTER_ROADMAP

**Owner:** Project Director (Bachelor Project Manager bot)  
**Last synced:** 2026-11-14 18:12 Europe/Paris, against BE baseline `41dd90b` / FE ui-baseline `45c0e8f8`

Hard deadline: **Friday 18 December 2026** — VIA submission. This date is fixed. All other academic dates below are **to confirm with Mathias/supervisor**.

## Focus (everything else is secondary)

Through 18 December the project has two primary outcomes:

1. **A real conversational Race Engineer** — live voice pipeline (PTT → STT → V2 conversation grounded in telemetry/ML/Phase 5 → consistent ElevenLabs voice), **live-validated** in an EA F1 26 session.
2. **Both VIA reports** — Project Report and Process Report, drafted in parallel from now, using official guidelines recorded in [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md).

V2 product intent and completion criteria are in `/workspace/v2/SPEC.md` and `/workspace/v2/VISION.md` (box only, not in the repo). In short: the engineer must feel like a teammate in a Grand Prix; Phase 5 remains the sole authority for optional BOX/STAY_OUT calls (separate safety paths exist for mandatory, damage-repair and critical-tyre BOX); the LLM never invents telemetry or silently changes strategy.

## Milestone table

| ID | Milestone | Target | Completion criteria | Status |
| --- | --- | --- | --- | --- |
| M1 | V2 live voice complete and live-tested | **22–25 Nov 2026** | P1 BE live wiring landed and reviewed; foundational V2 PRs integrated or explicitly deferred; Mathias runs a real F1 26 session with his keys; `docs/V2_LIVE_TEST.md` (or equivalent) records pass/fail, latency, and issues. Status becomes Live-validated only with that evidence. | In progress (P1-BE on `cursor/v2-live`; V2 PRs open, not live-validated) |
| M2 | Feature freeze | **1 Dec 2026** (end of day; 2 Dec as hard limit), per Mathias's V2 vision/spec ("freeze Dec 1-2"). Supersedes the earlier ~30 Nov estimate. | No new feature scope unless it is required for M1 or the reports. Open work is finished, deferred, or cut. | Planned |
| M3 | Consolidate `feature/race-engineer-baseline` → `main` | Right after freeze (early Dec) | Integration branch merged to `main` with a **tagged rollback point**. Dependencies correct; required tests green; FE ui-baseline plan confirmed. | Planned (replaces the former “`main` is behind” risk) |
| M4 | Testing and evidence pack | Through freeze → **~7 Dec** | Evidence index complete enough for the reports: regression counts, replay notes, Phase 4/5 metrics write-up, live-test record, known gaps labelled honestly. | Planned (artefacts exist; write-up not started) |
| M5 | Project Report + Process Report full drafts | Start **now**; full drafts **~7 Dec 2026** | Drafts exist against official VIA guidelines. Gaps from [EVIDENCE_INDEX.md](EVIDENCE_INDEX.md) are either filled or explicitly scoped out. | Planned (no drafts in the repos today) |
| M6 | Supervisor review buffer | After M5, before M7 — **to confirm with Mathias/supervisor** | Supervisor comments received and addressed, or the window is recorded as unused. Meeting dates **to confirm**. Status 14 Nov: no supervisor review date requested yet; action on Mathias to request one (target week of 7 Dec) and to take the questions in [SUPERVISOR_QUESTIONS.md](SUPERVISOR_QUESTIONS.md), including (a)–(e) under Open academic items below. | Planned |
| M7 | Submission package | **~15 Dec 2026** (3-day buffer before the 18th) | Final reports, code pointer (expected: tagged `main`), evidence, and any required hand-in format — **format to confirm with Mathias/supervisor**. | Planned |
| M8 | Submit | **18 Dec 2026** | Package handed in. | Planned |

## Phases

**Now–25 Nov — Live voice and report start.** Finish P1-BE wiring, resolve the V2 PR stack (#34, #33, #36, #38, #39, FE #8), close draft #35 once #36 is confirmed to cover it, complete independent review of #32. Book and run the live voice test with Mathias (blocker: his time and paid-key approval). Open report outlines in parallel. Secondary work (P5 memory, P6 proactive radio) only if it does not delay M1 or M5.

**26 Nov–~2 Dec — Freeze, consolidate, stabilize.** Feature freeze 1 Dec (2 Dec hard limit). Merge validated work to the integration branches, then to `main` with a rollback tag (M3). No scope additions unless required for live-validation fixes or the reports.

**Early Dec–7 Dec — Evidence and full drafts.** ML evaluation write-up from existing Phase 4/5 metrics and the tyre-degradation notebook; replay and CI evidence; live-test write-up. Full report drafts by ~7 Dec.

**8–15 Dec — Review and polish.** Supervisor buffer (to confirm). Final wording, figures, evidence links, and the submission package by ~15 Dec.

**15–18 Dec — Submit.** Three-day buffer for format, printing/upload, and last corrections.

## Weekly plan

| Week | Dates | Priorities |
| --- | --- | --- |
| W1 | 14–21 Nov | P1-BE live wiring; review/merge path for the open V2 stack and #32; start both report outlines; schedule the live test and key approval with Mathias. |
| W2 | 22–28 Nov | **Live F1 26 voice test** (target 22–25 Nov); file live-test evidence; fix only what the test blocks; continue report drafting. |
| W3 | 29 Nov–5 Dec | Feature freeze; consolidate baseline → `main` with rollback tag; stabilize; evidence pack (incl. ML write-up). |
| W4 | 6–12 Dec | Full drafts ~7 Dec; supervisor review if scheduled; close evidence gaps that the reports still need. |
| W5 | 13–18 Dec | Polish; submission package ~15 Dec; submit 18 Dec. |

## Secondary / explicit non-goals for this window

P5 (memory and driver proposals) and P6 (proactive radio, after P1+P4) stay on the backlog unless the Development Lead shows they are required for a credible live voice demo. Branch cleanup, FE analytics tests, and CI expansion are useful but must not displace M1 or M5.

## Open academic items (to confirm with Mathias/supervisor)

Supervisor meeting dates; any intermediate faculty checkpoints. 18 December 2026 remains the working submission target; it is **not** stated in the public via.dk curriculum documents retrieved on 2026-11-14 (see risk R18).

**Near-term — Mathias to confirm with the supervisor** (full list in [SUPERVISOR_QUESTIONS.md](SUPERVISOR_QUESTIONS.md)):

- (a) whether a head-of-programme exemption exists for this solo project (STE-2024 requires groups of 2–3 unless exempted);
- (b) the official hand-in date and channel;
- (c) what AI-use disclosure, if any, is required in the reports;
- (d) the Software Engineering specific formalities guidelines, including any page or character limits;
- (e) whether the Process Report is a separate assessed document (joint regulations §8.1 exam form 3 versus form 4).

Also ask whether formal UML is expected, whether appendices are allowed, and whether the EA UDP specification may be reproduced in an appendix.
