# MASTER_REQUIREMENTS

**Owner:** Project Director (Bachelor Project Manager bot). Technical status columns are verified by the Development Lead.  
**Last synced:** 2026-11-14 18:51 Europe/Paris  
**Authoritative source:** Mathias's scope decision of 14 Nov 2026, recorded in [`/workspace/pm/requirements/SCOPE_ALIGNMENT_2026-11-14.md`](/workspace/pm/requirements/SCOPE_ALIGNMENT_2026-11-14.md) (sections 1–8). Standing product rules from [`/workspace/v2/SPEC.md`](/workspace/v2/SPEC.md) are included where they constrain those decisions: Phase 5 is the sole authority for optional BOX / STAY_OUT; the system must never invent telemetry; dynamic speech must use the same library voice as the prerecorded clips.

This document is the master functional requirements set for the intended final product. It supersedes earlier “secondary / deferred” labels where they conflict with the 14 Nov 2026 owner decisions (A–E YES, F NO). It does not invent implementation status or effort. Current-state evidence is cited from `/workspace/reports/completeness_audit.md` (code-verified vs BE baseline `19e99c7`, BE `#40` `cursor/v2-live` `@864e577`, FE `#8` `@8522094`), `/workspace/pm/status/TECH_AUDIT_2026-11-14.md` (18:27–18:28 Europe/Paris; baseline also cited there as `7e631d3` for the `#32` merge; `#40` timeout items superseded at `@864e577`), `/workspace/pm/audit/vision_baseline_2026-11-14.md`, and `/workspace/pm/audit/github_evidence_2026-11-14.md`.

Nothing below is **Live-validated**: no real EA F1 26 session record exists ([EVIDENCE_INDEX.md](EVIDENCE_INDEX.md); TECH_AUDIT L48, L126).

## Standing product rules (SPEC / D01)

These rules apply to every requirement in this file.

1. **Phase 5 is the sole authority for optional BOX / STAY_OUT.** Separate safety paths exist for mandatory, damage-repair and critical-tyre BOX (D01; SPEC.md §2, §7; VISION.md L14–15). P6 and the LLM improve communication; they must not replace or silently change that decision (SCOPE_ALIGNMENT §5; SPEC.md L23, L56).
2. **Never invent telemetry or unavailable measurements.** Every number, estimate or recommendation must come from verified telemetry, existing strategy or ML outputs, or an explicitly identified calculation. If the figure is missing or stale, say so and state uncertainty (SPEC.md L21–23, L56; SCOPE_ALIGNMENT §3).
3. **One consistent library voice.** Dynamic TTS is allowed only when the voice id matches the prerecorded ElevenLabs library (`voice_decision()`; SPEC.md §5 L35–37). A second gender must be a second complete library, not a mismatched id (SCOPE_ALIGNMENT §6).
4. **Information versus game control.** Answering a question or recommending a compound or pit is informational. Changing an in-game pit setting or selected compound is an action. Game-control implementation requires Mathias's explicit approval (SCOPE_ALIGNMENT §4). Do not assume the UDP telemetry interface can send commands into F1 26.

## Priority and status

| Priority | Meaning |
| --- | --- |
| **Essential** | Required for the first complete V2 live voice test (M1) or is already on the integrated V1 path that M1 must preserve. M1 itself must not be delayed for later work (SCOPE_ALIGNMENT §1, §8). |
| **Essential-after-M1** | Required for the intended final product, implemented after the first complete live test. Includes native-info parity, P6, and personalization (SCOPE_ALIGNMENT §8 steps 3–4). |
| **Post-live-test** | Starts only after core software is integrated and live-tested, then stabilised. Packaging (decision E). |
| **Separately-assessed** | Feasibility or a later validation track. Implementation is not authorised by this document alone (game control; profile-based strategy changes). |

Status uses exactly one of the five buckets in [README.md](README.md): **Planned** / **Implemented** / **Automated-tested** / **Fully integrated** / **Live-validated**. The value is the highest bucket honestly earned; a bucket is not skipped without evidence. Where a requirement is only partly present, the bucket describes the furthest honest slice and the gap is stated.

**Effort:** pending Development Lead estimate, wherever a figure would otherwise be required.

## Coverage today

Labels are against the clarified 14 Nov 2026 vision, not against “code exists.” **Covered** = the intended driver-facing behaviour is present on an integrated or (for V2) automated-tested path, except that nothing is live-validated. **Partial** = a material part exists, but a stated gap remains. **Missing** = not started on the intended path, or blocked.

| ID | Requirement | Coverage | Highest earned bucket |
| --- | --- | --- | --- |
| FR-CONV-01 | Natural two-way voice in a race | Partial | Automated-tested (open `#40` + FE `#8`, not merged) |
| FR-CONV-02 | Push-to-talk microphone | Partial | Fully integrated (desktop Right Ctrl); FE path Automated-tested, unmerged |
| FR-CONV-03 | Natural paraphrases, not hardcoded Q&A | Partial | Automated-tested (`#40`) |
| FR-CONV-04 | Contextual follow-ups in one conversation | Partial | Automated-tested (`#41` in `#40`, 30/30) |
| FR-CONV-05 | Grounded answers; never invent telemetry | Partial | Automated-tested (`#34`/`#38` in `#40`); smoke had a residual phrasing issue |
| FR-CONV-06 | Use ML / Phase 5 in answers; never change the plan | Partial | Automated-tested (`#40`); proposals stored only |
| FR-CONV-07 | Concise replies, acceptable latency, one holding line | Partial | Automated-tested (component caps); no e2e race latency; ack clips not generated |
| FR-CONV-08 | Consistent library voice | Partial | Fully integrated (V1 `voice_decision`); V2 TTS Automated-tested, unmerged |
| FR-PARITY-01 | Native-command research and parity matrix | Missing | Planned — pending parity matrix (Development Lead research) |
| FR-PARITY-02 | Informational parity with the in-game engineer | Partial | Planned for the verified native list — pending parity matrix (Development Lead research). Some illustrative questions already have V1/V2 answers (see scenarios). |
| FR-CTRL-01 | Feasibility assessment of game-control actions | Missing | Planned (Separately-assessed) |
| FR-CTRL-02 | Never claim an unverified in-game action | Covered (rule) | Fully integrated as a standing constraint (no control path exists) |
| FR-PRO-01 | Intelligent V2 proactive radio (P6) | Missing (P6 live path) | Planned for P6; V1 proactive radio is Fully integrated |
| FR-PRO-02 | Battle recognition; no gap nagging | Partial | Fully integrated (V1 `battle_radio`); P6 2.5→1.5 s rule not live |
| FR-PRO-03 | Warn on meaningful condition changes | Partial | Fully integrated (V1 SC/VSC/red, damage); P6 “meaningful change” policy not live |
| FR-PRO-04 | Proactive tyre, fuel and ERS information | Partial | Fully integrated (V1 tyre/fuel radio); no ERS advice model |
| FR-PRO-05 | Reliable BOX instructions | Partial | Fully integrated (Phase 5 + safety paths, via `live_race_engineer`); not live-validated |
| FR-PRO-06 | Critical priorities and interruptions | Partial | Fully integrated (BE `audio_bus`); FE preemption Automated-tested in `#8` |
| FR-PRO-07 | No duplicate audio or inconsistent voices | Partial | Fully integrated (BE `#32` + `voice_decision`); FE single player in unmerged `#8` |
| FR-PRO-08 | Know when to remain silent | Partial | Fully integrated (V1 suppression/dedup); V2 P6 silence policy not live |
| FR-STRAT-01 | Phase 5 authority + live validation | Partial | Fully integrated (decisions); live validation and `PHASE_5_VALIDATION.md` missing |
| FR-STRAT-02 | Tyre degradation and fuel prediction | Partial | Fully integrated (forecasts + radio); not live-validated; live modes use naïve baselines |
| FR-STRAT-03 | ERS monitoring and useful advice | Partial | Fully integrated (raw `ers_store_pct` only); advice model Missing |
| FR-STRAT-04 | Opponent awareness and traffic intelligence | Partial | Fully integrated (UDP gaps, ATTACK scores, shadow traffic); not in live radio as opportunities |
| FR-STRAT-05 | Undercut / overcut analysis | Partial | Fully integrated (Phase 8 shadow + Q&A); not in proactive radio (D01) |
| FR-STRAT-06 | Pre-race strategy capabilities | Partial | Implemented (API + UI); not operational (`operational_promoted: false`, D01) |
| FR-PERS-01 | Historical driver profiling | Partial | Fully integrated (Phase 7 DNA + Profile page); one shipped Smooth Driver profile |
| FR-PERS-02 | Four categories influence communication style | Missing | Planned (taxonomy Implemented; no live style adaptation) |
| FR-PERS-03 | Working male/female voice selection | Missing (applied) | Implemented (stored only); applied selection blocked pending a second library |
| FR-PERS-04 | Working radio verbosity preference | Partial | Implemented (stored); not applied to live proactive radio |
| FR-PERS-05 | Profile-based strategy changes | Missing | Planned (Separately-assessed); activation refused by design |
| FR-APP-01 | Single launcher and `.env.example` | Missing | Planned (split scripts exist; no `.env.example`) |
| FR-APP-02 | Packaged Windows `.exe` | Missing | Planned |
| FR-APP-03 | Reliable database persistence | Partial | Implemented (`pg_sink`, optional); schema/durability gaps remain |
| FR-APP-04 | Complete frontend / backend integration | Partial | Fully integrated (V1); V2 requires unmerged `#40` then FE `#8` |
| FR-APP-05 | Live dashboards and historical analytics | Partial | Fully integrated (routes match); history needs Postgres |
| FR-APP-06 | Race-session detection and management | Partial | Fully integrated (lifecycle + tests); not live-validated |
| FR-APP-07 | Replay and automated testing | Partial | Fully integrated (BE replay + safe regression); FE has no CI |
| FR-APP-08 | Strategy visualisations | Partial | Fully integrated (live `pitPlan` read-only); pre-race lab not operational |

---

## FR-CONV — Conversational Race Engineer

Priority **Essential**. Milestone **M1** (integrate the conversational V2 pipeline, then the first complete live F1 26 voice test; 22–25 Nov 2026). Do not delay M1 for Essential-after-M1 or later work (SCOPE_ALIGNMENT §1, §8).

### FR-CONV-01 Natural two-way voice conversation during races

- **Driver-facing behaviour:** The driver speaks during a race and hears a natural engineer reply, as one system: push-to-talk → speech-to-text → V2 conversation grounded in live telemetry, ML and Phase 5 → consistent ElevenLabs voice (SCOPE_ALIGNMENT §3; SPEC.md §2; VISION.md L8–16; MASTER_ROADMAP primary outcome 1).
- **Priority:** Essential
- **Status:** Automated-tested
- **Evidence:** V2 stack is on open BE `#40` (`cursor/v2-live` `@864e577`) and FE `#8` (`@8522094`), not on the integration baseline or `main` (TECH_AUDIT L45–46, L81; completeness_audit.md L190). V2+voice tests **193/193/0/0/0** and safe regression **1608/1568/0/0/40** on `#40` `@864e577` (TECH_AUDIT L11). Real-API smoke of 14 Nov 18:04 Europe/Paris (`#40` `@2e816d4`) used Mathias's keys (LLM 3.7 s, TTS 4.6 s) — smoke only, not a race (TECH_AUDIT L48; EVIDENCE_INDEX).
- **Gap:** Not merged; not live-validated. Holding-line clips not generated on Mathias's PC; smoke re-run after phrasing/timeout work is outstanding (TECH_AUDIT L11, L110). Baseline/ui-baseline still centre on V1 talkback + `/ask` and a legacy Realtime path (completeness_audit.md L190).
- **Dependencies:** Merge `#40` after it absorbs current baseline work (`#32`), then merge FE `#8` (needs `/talk` from `#40`; completeness_audit.md L105). Ack clip generation; independent review; Mathias's live session (R02).
- **Milestone:** M1
- **Acceptance evidence:** Automated: V2+voice suite green on the merged integration branch. Live: dated record in `docs/V2_LIVE_TEST.md` (or equivalent) of a real F1 26 session with microphone, UDP and keys, including the M1 scenarios in TECH_AUDIT L133–136.
- **Effort:** pending Development Lead estimate

### FR-CONV-02 Push-to-talk microphone interaction

- **Driver-facing behaviour:** The driver holds a bound key (desktop Right Ctrl initially, or an already-bound wheel control) to talk to the engineer (SCOPE_ALIGNMENT §3; SPEC.md L15; VISION.md L8).
- **Priority:** Essential
- **Status:** Fully integrated for desktop PTT on the BE baseline; Automated-tested for the FE typed-ask / ack path in unmerged `#8`
- **Evidence:** Desktop Right Ctrl (or bound wheel) → 16 kHz PCM → faster-whisper `tiny` or `gpt-4o-mini-transcribe` is on the BE baseline (vision_baseline.md conversational table; TECH_AUDIT L59–60 as cited there). FE `#8` “Ask the engineer” + `talkback_ack` playback: 29/29 node tests, not merged (TECH_AUDIT L45, L66). `radio_ptt` hardware prefs are applied live via talkback (completeness_audit.md L73, L77).
- **Gap:** Live capture remains the desktop process, not a browser upload (vision_baseline). Wheel button unbound until registered on the Profile page; T248R not bound (BE README Limitations, cited in vision_baseline). Dashboard `push_to_talk` flag is stored only (completeness_audit.md L77).
- **Dependencies:** Same merge path as FR-CONV-01 for the V2 FE path.
- **Milestone:** M1
- **Acceptance evidence:** Automated: existing talkback / FE radio tests remain green. Live: PTT in a real F1 26 session is recorded in the live-test note.
- **Effort:** pending Development Lead estimate

### FR-CONV-03 Understand paraphrases; not a fixed phrase list

- **Driver-facing behaviour:** The engineer understands different ways of asking the same question. This is not a collection of hardcoded question-and-answer responses (SCOPE_ALIGNMENT §3).
- **Priority:** Essential
- **Status:** Automated-tested
- **Evidence:** V2 uses an LLM conversation layer with a Race Context Builder / validated facts (`#36`, `#34`, `#38` inside `#40`; TECH_AUDIT L45, L61; SPEC.md §6). Tests exist for follow-ups and missing telemetry on the V2 stack (SPEC.md §8 item 7; TECH_AUDIT L11, 193/193).
- **Gap:** Not merged; not live-validated. Residual robotic phrasing was heard on the 18:04 smoke; later phrasing work was not re-smoked (TECH_AUDIT L61, L11).
- **Dependencies:** FR-CONV-01 merge and live test.
- **Milestone:** M1
- **Acceptance evidence:** Automated: paraphrase / intent tests on the V2 suite (no new hardcoded Q&A table). Live: the driver asks the same fact in more than one wording during the M1 session and receives a grounded answer.
- **Effort:** pending Development Lead estimate

### FR-CONV-04 Contextual follow-ups in one coherent conversation

- **Driver-facing behaviour:** A sequence such as “How are my tyres?” → “Can they last another five laps?” → “What would you recommend?” stays one conversation. The engineer uses tyre degradation, remaining distance, available predictions and Phase 5, without the driver repeating context (SCOPE_ALIGNMENT §3; SPEC.md L47–48).
- **Priority:** Essential
- **Status:** Automated-tested
- **Evidence:** `#41` `memory.py` / `proposals.py` (30/30 tests) is included in `#40`, not the baseline (TECH_AUDIT L62). Follow-ups and referents (“he”) are in the V2 dialogue (TECH_AUDIT L62; vision_baseline.md).
- **Gap:** Not merged; not live-validated. Confirmed driver proposals are stored only and must not change the Phase 5 plan (TECH_AUDIT L62; VISION.md L14–15).
- **Dependencies:** FR-CONV-01; RaceFacts / ModelFacts freshness (FR-CONV-05, FR-CONV-06).
- **Milestone:** M1
- **Acceptance evidence:** Automated: existing 30/30 memory/follow-up tests remain green. Live: the tyre follow-up chain (or equivalent) is recorded in `docs/V2_LIVE_TEST.md`.
- **Effort:** pending Development Lead estimate

### FR-CONV-05 Grounded answers; never invent measurements; state uncertainty

- **Driver-facing behaviour:** Every number comes from live telemetry, a verified calculation, or a cited strategy/ML output. If a measurement is unavailable or a prediction is unreliable, the engineer says so and does not invent it (SCOPE_ALIGNMENT §3; SPEC.md L21–23, L56).
- **Priority:** Essential
- **Status:** Automated-tested
- **Evidence:** `#34` RaceFacts and `#38` ModelFacts are in `#40`. Conversation must quote verified telemetry / Phase 4–5 brief facts or say the figure is unavailable; a stale brief makes the fact absent / “not current” (TECH_AUDIT L61). `ValidatingLlm` is automated-tested and was smoke-tested (TECH_AUDIT L58 as updated at L11).
- **Gap:** Smoke `@2e816d4` volunteered a missing stint-length line (TECH_AUDIT L61). That must not recur after the phrasing work. Not live-validated.
- **Dependencies:** Fresh Phase 5 / tyre / fuel facts (requires `live_race_engineer` running; TECH_AUDIT L118).
- **Milestone:** M1
- **Acceptance evidence:** Automated: missing-telemetry and validation tests green. Live: a question whose fact is absent is answered with an explicit unavailability / uncertainty line, not a made-up number.
- **Effort:** pending Development Lead estimate

### FR-CONV-06 Integrate ML predictions and Phase 5; never silently change strategy

- **Driver-facing behaviour:** When the driver asks what to do, the engineer uses the current Phase 5 call and available predictions, and explains them. The driver may propose a plan; the AI never silently changes the active strategy (SCOPE_ALIGNMENT §3; SPEC.md L23, L56; VISION.md L14–15; D01).
- **Priority:** Essential
- **Status:** Automated-tested
- **Evidence:** ModelFacts / Phase 5 brief are on `#40` (TECH_AUDIT L61–62). LLM must not issue pit calls (D01; TECH_AUDIT standing rules L49). Confirmed proposals are stored only (TECH_AUDIT L62).
- **Gap:** Not merged; not live-validated. A live V2 session still needs `python -m telemetry.live_race_engineer` or there is no current Phase 5 call on the radio path (TECH_AUDIT L118).
- **Dependencies:** FR-STRAT-01; FR-CONV-01.
- **Milestone:** M1
- **Acceptance evidence:** Automated: tests that a conversational reply cannot override BOX / STAY_OUT. Live: “Should we box?” / “Can we extend?” quotes a fresh Phase 5 forecast and the strategy does not change (TECH_AUDIT live-test list).
- **Effort:** pending Development Lead estimate

### FR-CONV-07 Concise natural replies and acceptable latency

- **Driver-facing behaviour:** Replies stay short and natural while the driver is racing. If the answer is slow, the driver hears one holding line, then the answer — never twice for one question (SCOPE_ALIGNMENT §3; SPEC.md L38, L40; TECH_AUDIT L135).
- **Priority:** Essential
- **Status:** Automated-tested (caps and FE playback); holding clips and e2e race latency not done
- **Evidence:** At `#40` `@864e577`, live LLM timeout default is 5 s and LLM plus talkback synth are capped at 12 s total; timeout falls back to the rules draft; TECH_AUDIT L11 states model wording can be heard live (not re-smoked). Smoke component times: LLM 3.7 s, TTS 4.6 s (TECH_AUDIT L48, L63). FE `#8` `@8522094` plays `talkback_ack` (29/29); PHASE9_ACK_001/002 have not been generated on Mathias's PC (TECH_AUDIT L110). **No end-to-end live-race latency record** (TECH_AUDIT L63).
- **Gap:** Ack clips missing; smoke re-run outstanding; no measured race e2e latency.
- **Dependencies:** Clip generation on Mathias's PC (`python -m telemetry.phase9_radio_build`; TECH_AUDIT L110). Paid-key approval already given for limited test calls (R08 / TECH_AUDIT).
- **Milestone:** M1
- **Acceptance evidence:** Automated: timeout / ack / “never twice” tests on `#40` / FE `#8`. Live: one holding line then the answer on a slow question; e2e latency recorded in the live-test note.
- **Effort:** pending Development Lead estimate

### FR-CONV-08 Consistent selected engineer voice

- **Driver-facing behaviour:** The engineer always sounds like the same selected voice. No unexpected voice switch and no robotic fallback unless Mathias has approved that policy (SPEC.md §5 L35–37; SCOPE_ALIGNMENT §5 “no … inconsistent voices”).
- **Priority:** Essential
- **Status:** Fully integrated for V1 `voice_decision` on the baseline; Automated-tested for V2 TTS on `#40`
- **Evidence:** `voice_decision()` allows dynamic TTS only when the id equals the library voice `VsQmyFHffusQDewmHB5v`; mismatch is silence, not another voice (TECH_AUDIT L64; completeness_audit.md L60). 18:04 smoke matched that library voice (TECH_AUDIT L48). FE `#8` is a confirmed single player and removes the Realtime `alloy` second voice; ui-baseline still has Realtime (TECH_AUDIT L66; vision_baseline.md).
- **Gap:** FE `#8` not merged, so the base UI can still produce a second voice via Realtime (vision_baseline). A working male/female *choice* is FR-PERS-03 and must still obey this rule.
- **Dependencies:** FE `#8` merge; any second voice (FR-PERS-03) requires a complete second library.
- **Milestone:** M1 (consistency); voice *choice* is Essential-after-M1 (FR-PERS-03)
- **Acceptance evidence:** Automated: `voice_decision` mismatch tests; FE single-player tests (29/29). Live: only the library voice is heard in the M1 session.
- **Effort:** pending Development Lead estimate

---

## FR-PARITY — Native F1 26 Race Engineer information

Core requirement: the AI engineer must be able to answer, through natural conversation, every race-related information request that the original in-game F1 26 Race Engineer can answer. The driver must not lose informational functionality by choosing the AI engineer (SCOPE_ALIGNMENT §2). Classification of each native capability is **pending parity matrix (Development Lead research)**. Older F1 titles may be used as references only and must not automatically be treated as confirmed F1 26 capabilities.

### FR-PARITY-01 Feature-parity research and matrix

- **Driver-facing behaviour:** Not a driver-facing feature itself. It produces the verified list of native commands/capabilities against which FR-PARITY-02 is accepted.
- **Priority:** Essential-after-M1 for implementation; the research runs **in parallel now** and must not delay M1 (SCOPE_ALIGNMENT §8 step 3; roadmap WP-PAR).
- **Status:** Planned
- **Evidence:** Assigned to the Development Lead on 14 Nov 2026 (SCOPE_ALIGNMENT §2). No matrix exists in this workspace at last sync.
- **Gap:** Full list not yet researched from official EA documentation, command lists, community documentation, and direct F1 26 menu verification where necessary.
- **Dependencies:** Access to F1 26 menus (Mathias) and published docs. Does not depend on the V2 merge.
- **Milestone:** Research in parallel with M1; matrix before WP-PAR implementation
- **Acceptance evidence:** A complete matrix with columns: native command or capability; expected behaviour; whether V2 already supports it; required UDP or other source; whether that data is available in live gameplay; missing implementation; required automated and live tests; class **Supported** / **Partially Supported** / **Unsupported** / **Unavailable** from the available game interfaces (SCOPE_ALIGNMENT §2). Capabilities that cannot be sourced from supported interfaces are classified **Unavailable**, not invented (see R21).
- **Effort:** pending Development Lead estimate

### FR-PARITY-02 Informational coverage of verified native requests

- **Driver-facing behaviour:** Once a native information request is confirmed in the matrix, the driver can ask for it in natural language (not only as a fixed phrase) and receive a grounded answer, or a clear statement that the data is unavailable (SCOPE_ALIGNMENT §2–3; FR-CONV-03, FR-CONV-05).
- **Priority:** Essential-after-M1
- **Status:** Planned for the verified native list — **pending parity matrix (Development Lead research)**. Some illustrative questions already have partial V1 talkback or V2 fact coverage (see scenarios). That does not complete this requirement.
- **Evidence:** Current V1/V2 fact coverage for gaps, tyres, fuel, Phase 5, flags and (raw) ERS is summarised in TECH_AUDIT L61, L71–76 and completeness_audit.md (d), (h). Teammate behaviour, official forecast detail, “who has the fastest lap,” and similar items are **not** confirmed as live UDP facts in those audits.
- **Gap:** Pending the matrix. Implementation of missing *Supported* / *Partially Supported* items follows M1. Items classed **Unavailable** are not built by inventing data (FR-CONV-05; R21).
- **Dependencies:** FR-PARITY-01; FR-CONV-01 (natural conversation path); available UDP or other live sources.
- **Milestone:** After M1 (SCOPE_ALIGNMENT §8 step 3)
- **Acceptance evidence:** For each matrix row: the automated and live tests listed in that row. Until the matrix exists, the illustrative questions below are **initial acceptance scenarios only**. They are **not a verified exhaustive list of native F1 26 commands** (SCOPE_ALIGNMENT §2).

**Initial acceptance scenarios (illustrative, not a verified native F1 26 list)**

Race information:

- What's my current position?
- Who is ahead of me?
- Who is behind me?
- What's the gap to the next car?
- What's my teammate doing?
- Give me a full race update.
- What's my last lap time?
- What's my fastest lap?
- Who has the fastest lap?

Tyres and strategy:

- How are my tyres?
- What's my current tyre wear?
- How many laps can these tyres last?
- What tyres is the car ahead using?
- When should I pit?
- What's our current strategy?
- Can we extend this stint?
- Would an undercut work?
- What happens if we pit now?

Car status:

- How much fuel do I have?
- Will I have enough fuel to finish?
- How's the ERS battery?
- Do I have any damage?
- Is my front wing damaged?
- How is the car performing?

Weather and race conditions:

- What's the weather forecast?
- Is it going to rain?
- When should we switch to intermediates?
- What's happening with the Safety Car?
- How many laps are remaining?

- **Effort:** pending Development Lead estimate (after the matrix)

---

## FR-CTRL — Game control (separately assessed)

Informational coverage is the priority. Game-control capabilities are separately assessed. Any implementation requires Mathias's approval (SCOPE_ALIGNMENT §4).

### FR-CTRL-01 Feasibility assessment of native engineer actions

- **Driver-facing behaviour:** None until Mathias approves an implementation. The assessment must distinguish information (explain which compound; recommend a pit) from actions (change the next-stop compound or an in-game pit setting) (SCOPE_ALIGNMENT §4).
- **Priority:** Separately-assessed
- **Status:** Planned
- **Evidence:** No control path is documented. Audits and D01 assume UDP is telemetry-in only. SCOPE_ALIGNMENT §4 forbids assuming UDP can send commands back to the game.
- **Gap:** Investigate which native engineer actions can realistically be replicated through supported interfaces. Report findings to Mathias before any implementation.
- **Dependencies:** FR-PARITY-01 (native action list). Does not block M1 or informational parity.
- **Milestone:** Assessment may run in parallel; implementation is not scheduled
- **Acceptance evidence:** A short feasibility note: candidate actions, supported interface (if any), how execution would be verified, residual risk. No code lands without written approval.
- **Effort:** pending Development Lead estimate

### FR-CTRL-02 Do not claim an unverified in-game action

- **Driver-facing behaviour:** The engineer never says that an in-game setting was changed unless execution has been verified (SCOPE_ALIGNMENT §4).
- **Priority:** Essential (standing constraint) and Separately-assessed for any future action path
- **Status:** Fully integrated as a constraint — there is no implemented game-control path to mis-report
- **Evidence:** SCOPE_ALIGNMENT §4; no send-to-game interface is claimed in TECH_AUDIT or completeness_audit.md.
- **Gap:** If a future approved control path is built, verification must be part of that design.
- **Dependencies:** FR-CTRL-01, if ever approved
- **Milestone:** Standing rule
- **Acceptance evidence:** Code review / tests that conversational replies do not assert completed in-game actions. Live: no such claim is made in recorded sessions.
- **Effort:** none unless a control path is approved

---

## FR-PRO — Intelligent proactive communication

P6 is decision B: YES — the highest functional priority after the working conversational pipeline. It must improve the existing V1 proactive radio and **must not** replace Phase 5 decision authority (SCOPE_ALIGNMENT §1, §5). Do not delay M1 to start P6 (SCOPE_ALIGNMENT §1).

### FR-PRO-01 Intelligent V2 proactive radio (P6)

- **Driver-facing behaviour:** The engineer behaves like a real race engineer: it speaks unprompted when strategic information matters, and stays quiet when it does not. It is not a chatbot that occasionally plays notifications (SCOPE_ALIGNMENT §5; SPEC.md §3–4).
- **Priority:** Essential-after-M1 (highest functional priority after FR-CONV)
- **Status:** Planned on the live path. V1 unprompted radio is Fully integrated (not live-validated).
- **Evidence:** Today, unprompted speech is V1 radio (`select_call` / `live_race_engineer.publish_radio`) (TECH_AUDIT L65, L117). `#33` `policy.py` exists on `#40` but `policy.decide` is **not** on the live path — PreRaceIntro only (TECH_AUDIT L65; diagram_check D10).
- **Gap:** V2 “intelligent proactive policy” is not implemented on the live path (TECH_AUDIT L65; vision_baseline.md).
- **Dependencies:** M1 complete (conversational pipeline integrated and first live-tested). Must preserve FR-STRAT-01 / FR-PRO-05. See R25.
- **Milestone:** After M1 (SCOPE_ALIGNMENT §8 step 4); WP-P6
- **Acceptance evidence:** Automated: policy tests for speak / suppress / priority, and tests that P6 cannot issue or alter a Phase 5 optional BOX / STAY_OUT. Live: a stint in which V2 proactive calls occur without duplicating or contradicting Phase 5 / safety BOX.
- **Effort:** pending Development Lead estimate

### FR-PRO-02 Recognise close battles; avoid unnecessary gap announcements

- **Driver-facing behaviour:** When the driver is fighting another car, the engineer does not announce obvious gap changes (SCOPE_ALIGNMENT §5; SPEC.md L27, L30).
- **Priority:** Essential for the existing V1 behaviour (preserve at M1); Essential-after-M1 for any P6 refinement
- **Status:** Fully integrated (V1)
- **Evidence:** `battle_radio.py`: gap commentary is quiet inside 1.0 s and resumes past 1.5 s (TECH_AUDIT L70). Safety / BOX / fuel-critical are not suppressed by this rule (`#32`; TECH_AUDIT L44, L70).
- **Gap:** Not live-validated. The SPEC 2.5 s → 1.5 s “worth reporting” rule is P6 and not implemented (TECH_AUDIT L70; vision_baseline.md).
- **Dependencies:** WP-P6 for the SPEC refinement; V1 behaviour must remain during M1.
- **Milestone:** V1 preserved at M1; P6 refinement after M1
- **Acceptance evidence:** Automated: existing battle-suppression tests. Live: fight within ~1 s of another car with no gap nagging (TECH_AUDIT live-test list).
- **Effort:** pending Development Lead estimate (P6 refinement only)

### FR-PRO-03 Warn on meaningful changes in race conditions

- **Driver-facing behaviour:** The engineer warns about meaningful condition changes (for example Safety Car, VSC, red flag, and other material changes once P6 is defined) (SCOPE_ALIGNMENT §5; SPEC.md L26, L31).
- **Priority:** Essential for V1 flag / damage / safety radio; Essential-after-M1 for P6 “meaningful change” judgement
- **Status:** Fully integrated (V1 SC/VSC/red and related safety radio)
- **Evidence:** `track_status.py` → `publish_radio(..., kind="track")`; clips `FLAG_002`–`FLAG_006`; `#32` never suppresses these (TECH_AUDIT L76, L44). Published on the poll, not the next lap (TECH_AUDIT L76).
- **Gap:** Not live-validated. Broader “meaningful change” (pace, weather, window) is P6 and not live (TECH_AUDIT L65).
- **Dependencies:** `live_race_engineer` must be running (TECH_AUDIT L118). WP-P6 for non-flag judgement.
- **Milestone:** V1 preserved at M1; P6 after M1
- **Acceptance evidence:** Automated: `#32` safety-never-suppressed tests (101/101 radio tests cited in TECH_AUDIT L44). Live: trigger SC or equivalent during speech; it cuts in (TECH_AUDIT L136).
- **Effort:** pending Development Lead estimate (P6 portion)

### FR-PRO-04 Proactive tyre, fuel and ERS information

- **Driver-facing behaviour:** The engineer communicates important tyre, fuel and ERS information without being asked, when it is actually important (SCOPE_ALIGNMENT §5, §7).
- **Priority:** Essential for existing V1 tyre/fuel radio; Essential-after-M1 for useful ERS advice and P6 timing
- **Status:** Fully integrated for V1 tyre/fuel radio; Planned for useful ERS advice
- **Evidence:** Fuel: `fuel_critical` + Phase 5 `fuel_margin_laps` / `fuel_laps_left`; `#32` fixed the unspoken first warning; Suzuka warnings 25→5 (TECH_AUDIT L73). Tyres: Phase 5 `tyre_laps_to_cliff`, critical-tyre safety BOX at ≥70% wear (TECH_AUDIT L72). ERS: live UDP `battery.ers_store_pct` (packet 7) only; **no ERS model** (TECH_AUDIT L74; vision_baseline.md).
- **Gap:** No useful ERS advice beyond a raw percentage. P6 should time tyre/fuel/ERS talk so it is not chatter (FR-PRO-01, FR-PRO-08).
- **Dependencies:** FR-STRAT-02, FR-STRAT-03; WP-P6.
- **Milestone:** V1 tyre/fuel preserved at M1; ERS advice and P6 timing after M1
- **Acceptance evidence:** Automated: existing fuel/tyre radio tests; new ERS-advice tests once specified. Live: a stint in which important tyre/fuel (and, once implemented, ERS) calls are heard and are not duplicated.
- **Effort:** pending Development Lead estimate (ERS advice and P6 timing)

### FR-PRO-05 Reliable BOX instructions

- **Driver-facing behaviour:** When a box call is required, the driver hears a reliable BOX instruction. Optional BOX / STAY_OUT come only from Phase 5. Mandatory, damage-repair and critical-tyre BOX use the separate safety paths (SCOPE_ALIGNMENT §5; D01; SPEC.md §7).
- **Priority:** Essential
- **Status:** Fully integrated (not live-validated)
- **Evidence:** Phase 5 `decision_engine` / `strategy_sim` / `pit_window` on the baseline; safety BOX paths for mandatory / only_option / repair and critical tyre ≥70% (TECH_AUDIT L71; vision_baseline.md). `#32` re-review: decisions and box laps identical on 6 scenarios + 11 real windows (TECH_AUDIT L44). In V2, Phase 5 calls reach the radio via the V1 path, not the LLM, and require `live_race_engineer` (TECH_AUDIT L118).
- **Gap:** No `PHASE_5_VALIDATION.md`; not live-validated (R13; EVIDENCE_INDEX). Startup of `live_race_engineer` alongside V2 must be documented and used in the live test.
- **Dependencies:** FR-STRAT-01; launcher awareness (FR-APP-01) so the process is not forgotten.
- **Milestone:** Preserved at M1; Phase 5 live validation is part of M1 / M4 evidence
- **Acceptance evidence:** Automated: `#32` decision-identity and safety-BOX tests. Live: a session in which BOX / STAY_OUT match Phase 5 and are heard; a safety BOX is never suppressed.
- **Effort:** pending Development Lead estimate (validation write-up only; decision engine already integrated)

### FR-PRO-06 Critical radio priorities and interruptions

- **Driver-facing behaviour:** Critical radio cuts in on conversation or a holding line. The interrupted line is not repeated (SCOPE_ALIGNMENT §5; SPEC.md L31, L40; TECH_AUDIT L136).
- **Priority:** Essential
- **Status:** Fully integrated on the BE audio bus; Automated-tested for FE preemption in unmerged `#8`
- **Evidence:** BE priorities on baseline `audio_bus` (40 critical, 30 urgent, 25 cue, 20 talkback, 15 commentary, 10 info). Critical (BOX, damage, track, `tyres_limit`, `fuel_critical`, `repair:*`, `track:*`, or importance ≥ 5) preempts talkback (TECH_AUDIT L69). On `#40`, `POST /api/radio/speak` returns 409 for `interrupted`, `stale`, unconfigured voice, and `preempted` (TECH_AUDIT L66). FE `#8` maps 40/30/20/15 and is the browser preemption work; ui-baseline waited out the current clip (TECH_AUDIT L69).
- **Gap:** FE `#8` not merged; “holding line never said twice” is design, unverified live (TECH_AUDIT L69).
- **Dependencies:** FR-CONV-01 merge (FE `#8`).
- **Milestone:** M1
- **Acceptance evidence:** Automated: 409 / preemption tests on `#40` and FE `#8`. Live: trigger SC or BOX while the engineer is talking; it cuts in and the interrupted line is not replayed (TECH_AUDIT L136).
- **Effort:** pending Development Lead estimate

### FR-PRO-07 No duplicate audio or inconsistent voices

- **Driver-facing behaviour:** The driver never hears two overlapping voices or the same message twice in quick succession (SCOPE_ALIGNMENT §5; SPEC.md §5 L35–40).
- **Priority:** Essential
- **Status:** Fully integrated on the BE (`#32`, `audio_bus`, `voice_decision`); Automated-tested for the FE single player in unmerged `#8`
- **Evidence:** `#32` state-based dedup merged: no timers; Suzuka `fuel_critical` 25→5; radio tests 101/101 (TECH_AUDIT L44, L67). FE `#8` RadioAudioBus is a confirmed single player; Realtime removed (TECH_AUDIT L66). Voice consistency is FR-CONV-08.
- **Gap:** FE `#8` not merged. Not live-validated.
- **Dependencies:** FE `#8` merge (M1).
- **Milestone:** M1
- **Acceptance evidence:** Automated: `#32` radio tests; FE 29/29. Live: a stint with no overlapping or duplicated audio and one voice only.
- **Effort:** pending Development Lead estimate

### FR-PRO-08 Know when to remain silent

- **Driver-facing behaviour:** The engineer stays silent when a call would be obvious, recently said, or less important than the current situation, without using arbitrary cooldowns that hide safety-critical messages (SCOPE_ALIGNMENT §5; SPEC.md §4).
- **Priority:** Essential for V1 suppression; Essential-after-M1 for P6 silence policy
- **Status:** Fully integrated (V1 `#32` + battle suppression)
- **Evidence:** `#32` and `battle_radio` as cited under FR-PRO-02 and FR-PRO-07. SPEC forbids arbitrary cooldowns that suppress essential comms (SPEC.md L31).
- **Gap:** V2 contextual silence policy is P6 and not live (TECH_AUDIT L65).
- **Dependencies:** WP-P6.
- **Milestone:** V1 preserved at M1; P6 after M1
- **Acceptance evidence:** Automated: dedup / battle / safety-priority tests. Live: a full stint with no nagging and no missed safety call.
- **Effort:** pending Development Lead estimate (P6 portion)

---

## FR-STRAT — Race strategy (must stay visible)

### FR-STRAT-01 Phase 5 sole authority and live validation

- **Driver-facing behaviour:** Optional pit recommendations the driver hears are the Phase 5 decision, not an LLM invention. Mathias also needs written and live evidence that this authority holds in a real race (SCOPE_ALIGNMENT §7 “Phase 5 live validation”; D01; SPEC.md §7).
- **Priority:** Essential
- **Status:** Fully integrated (decision engine); live validation missing
- **Evidence:** See FR-PRO-05. `#32` replay identity on 6 scenarios + 11 real windows (TECH_AUDIT L44, L71). No `PHASE_5_VALIDATION.md` beside Phase 2.1/3/4 write-ups (EVIDENCE_INDEX; R13).
- **Gap:** Prose validation write-up and a dated live session.
- **Dependencies:** M1 session; report evidence pack (M4).
- **Milestone:** M1 (live check) and M4 (write-up)
- **Acceptance evidence:** Automated: existing Phase 5 / `#32` tests. Live: documented F1 26 session. Written: `PHASE_5_VALIDATION.md` or equivalent in the evidence pack.
- **Effort:** pending Development Lead estimate (write-up / live protocol)

### FR-STRAT-02 Tyre degradation and fuel prediction

- **Driver-facing behaviour:** The engineer can use tyre-degradation and fuel predictions when answering or calling (SCOPE_ALIGNMENT §7; SPEC.md L17, L26; VISION.md L5).
- **Priority:** Essential
- **Status:** Fully integrated (not live-validated)
- **Evidence:** Residual / tyre-deg modules and Phase 5 `tyre_laps_to_cliff` (`WEAR_CLIFF_PCT=70`) on baseline + `main`; fuel `fuel_margin_laps` / `fuel_laps_left` (TECH_AUDIT L72–L73; vision_baseline.md). **Live driving-mode scores use LORO naïve baselines; Ridge is diagnostics only** (TECH_AUDIT L74, L80).
- **Gap:** Not live-validated. No prose ML evaluation write-up yet (TECH_AUDIT L80; EVIDENCE_INDEX). The naïve-vs-Ridge split must be described honestly in the reports.
- **Dependencies:** None for existing forecasts; M4 for the write-up.
- **Milestone:** Preserved at M1; write-up in M4
- **Acceptance evidence:** Automated: existing forecast tests. Live: “How many laps can these tyres last?” / fuel-to-finish questions use a fresh forecast or an explicit unavailability line.
- **Effort:** pending Development Lead estimate (write-up only)

### FR-STRAT-03 ERS monitoring and useful advice

- **Driver-facing behaviour:** The driver can learn how the ERS battery stands and receive useful advice, not only a raw percentage (SCOPE_ALIGNMENT §5, §7; VISION.md L5 “ERS analysis”).
- **Priority:** Essential-after-M1 (must stay visible)
- **Status:** Fully integrated for raw `ers_store_pct`; Planned for useful advice
- **Evidence:** Packet 7 → `battery.ers_store_pct` on the baseline; `#34` was to add `ers_pct` to `RaceFacts`; **no ERS model** (TECH_AUDIT L74; vision_baseline.md).
- **Gap:** No ERS management model or advice. If a useful-advice design is infeasible in the remaining calendar, that must be flagged with alternatives (SCOPE_ALIGNMENT §7) rather than dropped silently.
- **Dependencies:** Available UDP fields (parity matrix may also list native ERS questions). Must not invent unavailable ERS metrics (FR-CONV-05).
- **Milestone:** After M1; kept visible through freeze reassessment
- **Acceptance evidence:** Automated: tests that advice quotes verified ERS facts only. Live: “How's the ERS battery?” and, once advice exists, a recommended use that does not invent data.
- **Effort:** pending Development Lead estimate

### FR-STRAT-04 Opponent awareness and traffic intelligence

- **Driver-facing behaviour:** The engineer is aware of nearby cars, gaps and traffic that affect the race, and can use that context in answers and (after P6) in proactive calls (SCOPE_ALIGNMENT §7; SPEC.md L19–20, L45).
- **Priority:** Essential-after-M1 for richer traffic intelligence in radio; existing UDP gaps are Essential to preserve
- **Status:** Fully integrated for live UDP gaps and ATTACK scoring; shadow traffic is not wired into lap radio
- **Evidence:** Live grid snapshot `opponent_field` from UDP; conversation gaps from the UDP snapshot, not the shadow worker (TECH_AUDIT L75). `GapContext` + ATTACK scoring in `decision_engine.py` (mode scores, not pit wording) (completeness_audit.md L90). Pit-rejoin / pit-exit traffic in `pit_rejoin_shadow.py`, surfaced in talkback Q&A (completeness_audit.md L87). Do not quote an overtake probability (`overtake_model.fit` is not called from `live_race_engineer`; TECH_AUDIT L75). Multiplayer wear/damage is often missing; 0 must not be spoken as “no damage” (TECH_AUDIT L75).
- **Gap:** Traffic and strategic opportunities are shadow or ask-only, not proactive radio (completeness_audit.md L81–93; vision_baseline.md).
- **Dependencies:** WP-P6 / FR-STRAT-05 for proactive use; FR-CONV-05 for honest missing-data wording.
- **Milestone:** UDP gaps preserved at M1; radio intelligence after M1
- **Acceptance evidence:** Automated: gap fact and “do not invent opponent damage” tests. Live: “Who is behind?” / gap follow-ups use live figures.
- **Effort:** pending Development Lead estimate (radio-intelligence portion)

### FR-STRAT-05 Undercut and overcut analysis

- **Driver-facing behaviour:** The driver can ask whether an undercut or overcut would work and, once P6 is in place, may hear that analysis proactively when it is genuinely relevant. It remains analysis, not a pit instruction. Phase 5 stays the sole authority for optional BOX / STAY_OUT (SCOPE_ALIGNMENT §7; illustrative question “Would an undercut work?”; D01).
- **Priority:** Essential-after-M1 (must stay visible). Putting shadow analysis onto proactive radio is a change of *wiring*, not a change of decision authority.
- **Status:** Fully integrated as Phase 8 **shadow** + talkback Q&A; not present in completed-lap or proactive radio
- **Evidence:** `opponent_strategy_shadow.py`, `shadow_undercut.py`, worker from `live_race_engineer.py` — background JSONL, not radio (completeness_audit.md L85–89). Talkback may answer “Can we undercut?” from experimental / shadow data, never as a pit instruction (completeness_audit.md L93). Production completed-lap radio must not contain `shadow_undercut` (`test_live_snapshots.py` L329–337; completeness_audit.md L88). D01: “Phase 8 and Phase 10 stay non-operational.”
- **Gap:** Not in proactive radio. D08 keeps this analysis visible and the roadmap records undercut/overcut in proactive radio as a post-M1 item. That must not make Phase 8 an operational pit authority (conflict with D01 to be kept explicit; see [RISKS_AND_DECISIONS.md](RISKS_AND_DECISIONS.md) D08 and R25).
- **Dependencies:** M1; WP-P6 so a new radio line still respects priorities and Phase 5.
- **Milestone:** After M1; kept visible
- **Acceptance evidence:** Automated: Q&A / P6 tests that undercut wording cannot issue BOX; existing “production radio has no `shadow_undercut` as a pit call” tests remain green. Live: “Would an undercut work?” is answered from available analysis or explicit unavailability, without changing the plan.
- **Effort:** pending Development Lead estimate

### FR-STRAT-06 Pre-race strategy capabilities

- **Driver-facing behaviour:** Pre-race strategy capabilities remain part of the intended product and must not be silently dropped (SCOPE_ALIGNMENT §7). SPEC.md §1 also requires a natural intro that never invents circuit, weather, starting position or strategy.
- **Priority:** Essential-after-M1 to keep visible. Making Phase 10 **operational** would be a scope change versus standing D01 and needs Mathias's confirmation if it is to be scheduled.
- **Status:** Implemented (API + `#strategy` UI); not operational
- **Evidence:** `PreRaceStrategyPage` talks to `/api/race-engineer/prerace/*` but `operational_promoted: false` (completeness_audit.md L115, L121; TECH_AUDIT L49, L82). V2 pre-race intro (one intro, no invented circuit) is on `#33`/`#40`, awaiting merge (vision_baseline.md). D01: Phase 10 stays non-operational.
- **Gap:** Not an operational planner. Shadow undercut is not drawn (completeness_audit.md L123).
- **Dependencies:** D01 unless Mathias authorises operational promotion. V2 intro depends on `#40` merge (M1).
- **Milestone:** V2 intro with M1; operational Phase 10 is not scheduled without a further decision. Kept visible.
- **Acceptance evidence:** Automated: intro “do not invent circuit” tests on `#40`. Live: at most one truthful intro. Operational planner: only if separately approved.
- **Effort:** pending Development Lead estimate (only if operational work is approved)

---

## FR-PERS — Driver personalization

Decision C and D: YES. Initially, adapting communication style is sufficient. Voice selection and radio verbosity must actually work, not merely be stored. Changes to strategic decisions based on driver profiles require separate validation (SCOPE_ALIGNMENT §1, §6).

### FR-PERS-01 Profiling from historical race performance

- **Driver-facing behaviour:** The system builds and displays a driver profile from historical race data already collected (SCOPE_ALIGNMENT §6).
- **Priority:** Essential-after-M1 as the data source for FR-PERS-02; the existing Profile path should be preserved now
- **Status:** Fully integrated (offline DNA + Profile page)
- **Evidence:** `driver_dna.py` archetypes and `build_profile` / `generate_profile` from PG telemetry; API `GET /api/profile`, `POST /api/profile/generate`; FE Profile page (completeness_audit.md L29–36). Shipped corpus primary is **Smooth Driver** (evidence 70.1) (completeness_audit.md L32). Labels are “descriptive of this corpus, not learned classes” (Phase 7 SUMMARY.md, cited in vision_baseline.md). `load_profile` does not open Postgres; missing file → `available: false` (TECH_AUDIT L77).
- **Gap:** Only one calibrated profile ships in the tree. Live strategy is not affected (completeness_audit.md L42) — by design until FR-PERS-05 is separately validated.
- **Dependencies:** Historical sessions in Postgres if a new profile is generated (FR-APP-03).
- **Milestone:** Preserve now; used by WP-PERS after M1
- **Acceptance evidence:** Automated: existing profile generate/load tests. Live / demo: Profile page shows the archetype used for communication style (FR-PERS-02).
- **Effort:** pending Development Lead estimate (only if additional profile-generation work is needed)

### FR-PERS-02 Four driver categories influence communication style

- **Driver-facing behaviour:** The four categories (Aggressive, Smooth, Racecraft, Adaptive) influence how the engineer speaks, appropriately to the profile. They do not, in this increment, change strategy (SCOPE_ALIGNMENT §6; completeness_audit.md L31).
- **Priority:** Essential-after-M1
- **Status:** Planned (taxonomy Implemented; no live communication adaptation)
- **Evidence:** Four primary archetypes plus Mixed / Insufficient Data in `driver_dna.py` L70–75 (completeness_audit.md L31). V2 exposes `driver_archetype` as an LLM fact on `cursor/v2-live` only — not wired into policy or V1 radio (completeness_audit.md L45, L13). `radio_orchestrator` has no `load_profile` (completeness_audit.md L43).
- **Gap:** “Live strategy is not affected” and no speech-style adaptation on the live path (completeness_audit.md L42–47).
- **Dependencies:** M1 conversational path; FR-PERS-01 artefact. Style-only changes; no Phase 5 hook (FR-PERS-05).
- **Milestone:** After M1; WP-PERS
- **Acceptance evidence:** Automated: given each archetype, radio/conversation style markers differ in the expected direction and Phase 5 output is unchanged. Live: with the shipped or a generated profile, the engineer’s wording is consistent with that category over a stint.
- **Effort:** pending Development Lead estimate

### FR-PERS-03 Working male/female voice selection

- **Driver-facing behaviour:** Choosing male or female in settings actually changes the engineer’s voice for both prerecorded clips and dynamic TTS. The two genders are two consistent libraries, never a mid-race mismatch (SCOPE_ALIGNMENT §1 D, §6; FR-CONV-08; SPEC.md §5).
- **Priority:** Essential-after-M1
- **Status:** Implemented for storage only; applied selection is blocked
- **Evidence:** Preference persisted in `models/phase7/engineer_preferences.json` (`male`/`female`, `status: "unavailable"`, stored only) (completeness_audit.md L57–63; vision_baseline.md). Only one `ELEVENLABS_VOICE_ID`; `voice_decision()` rejects non-library ids (completeness_audit.md L59–60). Profile page copy: “Coming soon — recorded clips are one voice” (completeness_audit.md L58).
- **Gap:** A second approved ElevenLabs library, matching env id, and clip rebuild are required. This has cost, generation time, and a voice-consistency risk (R22; D04 paid-call rule).
- **Dependencies:** Mathias's approval for ElevenLabs generation/spend (D04, R08); clip build pipeline; FR-CONV-08 tests extended to two libraries. Must not delay M1.
- **Milestone:** After M1; WP-PERS
- **Acceptance evidence:** Automated: selecting each gender routes clips and TTS to the matching library id; mismatch still yields silence, not a mixed voice. Live: both voices exercised in a session or a dedicated playback check, one consistent voice at a time.
- **Effort:** pending Development Lead estimate (includes library generation; cost is Mathias's approval)

### FR-PERS-04 Working radio verbosity preference

- **Driver-facing behaviour:** The stored radio style (minimal / balanced / detailed) changes how much the engineer says, not only a JSON field (SCOPE_ALIGNMENT §6).
- **Priority:** Essential-after-M1
- **Status:** Implemented (stored); not applied to live proactive radio
- **Evidence:** `radio_style` allowed values `minimal` / `balanced` / `detailed` are stored; the preference file states it is “Not applied to live radio. The engineer still speaks importance ≥ 4 (SPEAK_AT).” (completeness_audit.md L72–77; vision_baseline.md). Talkback may map a delivery tag only (completeness_audit.md L44).
- **Gap:** Verbosity of proactive radio is unchanged. Applying it must still respect FR-PRO-06 (safety calls are not trimmed away) and FR-PRO-08.
- **Dependencies:** WP-PERS; coordination with WP-P6 so style and policy do not conflict.
- **Milestone:** After M1; WP-PERS
- **Acceptance evidence:** Automated: the same race snapshot produces fewer / more non-critical lines under minimal vs detailed, while safety / BOX lines remain. Live: changing the preference is audible on the next session.
- **Effort:** pending Development Lead estimate

### FR-PERS-05 Profile-based strategy changes (separate validation)

- **Driver-facing behaviour:** Not in the current increment. If the profile were ever to change pit or mode decisions, that would need a separate validation track and Mathias's approval (SCOPE_ALIGNMENT §6).
- **Priority:** Separately-assessed
- **Status:** Planned (explicitly not live)
- **Evidence:** “Live strategy is not affected.” PDM `/activate` is always refused; `live_engineer_affected: false` (completeness_audit.md L13–14, L42, L46). Live ML bundle uses corpus Ridge + naïve baselines; no active PDM hook in `ml_models.py` (completeness_audit.md L47).
- **Gap:** Out of authorised scope until a separate validation is agreed.
- **Dependencies:** Separate Mathias decision; must not be bundled into WP-PERS style work.
- **Milestone:** Not scheduled
- **Acceptance evidence:** Only if later approved: a validation plan showing strategy changes are safe, tested, and live-checked.
- **Effort:** pending Development Lead estimate (only if authorised)

---

## FR-APP — Application, UX, packaging, and engineering hygiene

### FR-APP-01 Single launcher and configuration

- **Driver-facing behaviour:** Mathias can start the complete Race Engineer (API, live engineer, talkback, frontend, and documented configuration) with one Windows launcher, plus an `.env.example` that lists required keys without secrets (SCOPE_ALIGNMENT §1 A, §7, §8).
- **Priority:** Essential (delivery), but **must not delay M1**. Work may run in parallel because it is non-audio (SCOPE_ALIGNMENT §1).
- **Status:** Planned as a single launcher. Partial scripts exist.
- **Evidence:** Full live product needs the game, optional Postgres, FastAPI :8000, `live_race_engineer`, voice talkback :8765, and the FE static server :5173 (completeness_audit.md L131–141). BE `start-dev.ps1` starts the API only; FE `start-dev.ps1` starts the static server. The parent `BachelorProject\start-dev.ps1` described in the BE README is **not in the BE repo** (completeness_audit.md L142). **No `.env.example`** (completeness_audit.md L144–146; R13; R06 — OpenAI/ElevenLabs missing from root `requirements.txt`).
- **Gap:** One launcher, `.env.example`, and an explicit process list (including `live_race_engineer` for Phase 5 radio).
- **Dependencies:** None on the V2 audio path. Must not contend with `#40` / FE `#8` merge work.
- **Milestone:** Parallel with M1–stabilisation; WP-LAUNCH
- **Acceptance evidence:** Automated or scripted: documented keys start from `.env.example` in a dry run without leaking secrets. Live / operator: one launcher brings up the processes needed for a V2 session (game still launched by the user).
- **Effort:** pending Development Lead estimate

### FR-APP-02 Packaged Windows application (`.exe`)

- **Driver-facing behaviour:** After the core software is integrated and live-tested, and after stabilisation, Mathias has a packaged Windows application (SCOPE_ALIGNMENT §1 E, §7, §8 steps 6–7).
- **Priority:** Post-live-test
- **Status:** Planned
- **Evidence:** No PyInstaller, Electron, Tauri, cx_Freeze or Windows installer in the tree or docs (completeness_audit.md L157–164). READMEs describe an academic prototype and PowerShell dev scripts. The June Project Description delimited against large-scale deployment (vision_baseline.md); D08 reopens packaging as a post-live-test item only.
- **Gap:** Entire packaging pipeline is unstarted. This stack (Python, ML artefacts, audio, frontend) is a known feasibility risk (R23). If it threatens 18 Dec, alternatives must be presented rather than silently dropped (SCOPE_ALIGNMENT §7).
- **Dependencies:** M1 live test complete; essential-after-M1 features integrated enough to stabilise; WP-LAUNCH is a useful precursor. Reports (M5) continue in parallel and must not be blocked by packaging experiments.
- **Milestone:** After stabilisation; WP-PKG; final validation before 18 Dec
- **Acceptance evidence:** A documented installer or `.exe` start on Windows that launches the working integrated system; smoke of start-up plus a recorded limitation list. Live validation of the packaged build is required before calling this complete.
- **Effort:** pending Development Lead estimate

### FR-APP-03 Reliable database persistence

- **Driver-facing behaviour:** Historical sessions, analytics and profile generation still work after a restart; recorded data is not silently dropped (SCOPE_ALIGNMENT §7).
- **Priority:** Essential-after-M1 (must stay visible). Must not delay M1 (live test doc uses `F1_PG_ENABLED=0`; TECH_AUDIT L79).
- **Status:** Implemented (optional `pg_sink`); durability incomplete
- **Evidence:** `F1_PG_ENABLED` defaults **false**. Timescale DDL / compose are **not in git** (only `database/schema_f1_telemetry_mysql.sql`). Player batches are discarded on a failed flush; migrations 09–11 are not mounted; 180-day retention hook is absent (TECH_AUDIT L79). Engineer can run without the DB (degraded strategy/ML: “strategy/predictions unavailable”).
- **Gap:** Schema in git, failed-flush durability, retention, and a documented default for analytics use.
- **Dependencies:** Parallel, non-audio. Analytics (FR-APP-05) and new profile generation (FR-PERS-01) depend on a working DB.
- **Milestone:** Parallel after or alongside M1; kept visible at freeze reassessment
- **Acceptance evidence:** Automated: flush / migration tests. Operator: a recorded session survives restart and appears in `#sessions`.
- **Effort:** pending Development Lead estimate

### FR-APP-04 Complete frontend / backend integration

- **Driver-facing behaviour:** The UI and backend the driver uses in a race are one integrated system, including V2 talk and a single audio player (SCOPE_ALIGNMENT §7; MASTER_ROADMAP M1, M3).
- **Priority:** Essential
- **Status:** Fully integrated for V1; Automated-tested for V2 (`#40` + FE `#8` unmerged)
- **Evidence:** V1 path UDP → state → decision → radio → FE poll is coded and replay-tested, not live-validated (TECH_AUDIT L81). V2 live requires `#40` then FE `#8` with `F1_ENGINEER_V2_LIVE=1` (completeness_audit.md L105, L190). FE has no GitHub Actions; analytics has no test script (R10; TECH_AUDIT L81). `main` lags the integration branches (TECH_AUDIT snapshot; github_evidence; M3).
- **Gap:** Merge `#40` (after baseline sync) then `#8`; later M3 tagged consolidation to `main`. FE CI is still a gap.
- **Dependencies:** Independent review of `#40` and FE `#8`; `#40` must absorb `#32`.
- **Milestone:** M1 for V2 integration; M3 for `main`
- **Acceptance evidence:** Automated: BE and FE test counts on the integration branches after merge. Live: the M1 session uses the integrated FE/BE path.
- **Effort:** pending Development Lead estimate (merge/review remaining)

### FR-APP-05 Live telemetry dashboards and historical analytics

- **Driver-facing behaviour:** During a race the driver (or pit-wall view) can see live telemetry and radio; afterwards, historical analytics are available when sessions were recorded (SCOPE_ALIGNMENT §7 via complete FE/BE).
- **Priority:** Essential to preserve the live race-control page at M1; historical analytics Essential-after-M1 if the DB is made reliable
- **Status:** Fully integrated for routes; historical use is environment-dependent
- **Evidence:** Live `/simulated_final/` talks to `/telemetry`, radio, and `pitPlan` (completeness_audit.md L103). Analytics hash routes match BE `main.py` at `19e99c7` (completeness_audit.md L109–116). History needs Postgres with recorded sessions (completeness_audit.md L18, L125). ML page can 503 without a DB (completeness_audit.md L113).
- **Gap:** FR-APP-03 durability; no FE dashboard tests or CI (R10).
- **Dependencies:** FR-APP-03 for history; FR-APP-04 for V2 radio on the live page.
- **Milestone:** Live page preserved at M1; history kept visible
- **Acceptance evidence:** Live: race-control page runs in the M1 session. Historical: a recorded session opens in `#charts` / `#sessions` after FR-APP-03.
- **Effort:** pending Development Lead estimate (history / CI portion)

### FR-APP-06 Reliable race-session detection and management

- **Driver-facing behaviour:** The system knows when a session is provisional, live, ended, interrupted or a flashback, and does not invent a circuit or repeat a pre-race intro (SPEC.md §1; completeness_audit.md (h)).
- **Priority:** Essential (preserve at M1)
- **Status:** Fully integrated (not live-validated)
- **Evidence:** `session_lifecycle.py` states idle → provisional → live_confirmed / mismatch / ended / interrupted; exposed on `/telemetry`; flashback rewind in `live_race_engineer.py`; tests in `test_session_lifecycle.py` and hooks tests (completeness_audit.md L168–181; TECH_AUDIT L82).
- **Gap:** Pre-race menu may lack UDP until on track (provisional). A final-lap line can repeat after a flashback (BE README Limitations; vision_baseline.md). Not live-validated.
- **Dependencies:** None new for M1; flashback repeat is a known bug to watch in the live test.
- **Milestone:** M1 (live check)
- **Acceptance evidence:** Automated: existing lifecycle tests. Live: session start, a flashback if it occurs, and session end are recorded without an invented circuit or a spurious second intro.
- **Effort:** pending Development Lead estimate (only if flashback fix work is required)

### FR-APP-07 Replay and automated testing

- **Driver-facing behaviour:** Not directly driver-facing. Regression must remain replay-testable so later work (P6, parity, personalization) cannot silently break Phase 5 or safety radio (SCOPE_ALIGNMENT §7).
- **Priority:** Essential (engineering constraint; must stay visible)
- **Status:** Fully integrated for BE safe regression and replay; FE CI missing
- **Evidence:** Safe regression cited on `#40` `@864e577` as 1608/1568/0/0/40 (TECH_AUDIT L11). `#32` radio tests 101/101 (TECH_AUDIT L44). Replay procedure on baseline `docs/REPLAY.md` (EVIDENCE_INDEX). FE `#8` 29/29 locally; **no FE Actions** (EVIDENCE_INDEX; R05, R10). `#43` added CI on `cursor/v2-**` (TECH_AUDIT snapshot).
- **Gap:** FE CI; keep safe-regression green as new WPs land. Slow replay-tier results not cited in EVIDENCE_INDEX.
- **Dependencies:** Every post-M1 WP must add or update tests as listed on its FRs.
- **Milestone:** Continuous; evidence pack M4
- **Acceptance evidence:** Cited test counts on the integration branches after each WP; no unlabelled skips of safety / Phase 5 tests.
- **Effort:** pending Development Lead estimate (FE CI / any new suites)

### FR-APP-08 Strategy visualisations

- **Driver-facing behaviour:** The driver can see the current pit plan during a race. A fuller pre-race strategy visualisation remains visible as a product intent (SCOPE_ALIGNMENT §7).
- **Priority:** Essential to preserve live `pitPlan`; fuller planner follows FR-STRAT-06
- **Status:** Fully integrated for read-only live `pitPlan`; pre-race lab not operational
- **Evidence:** Live `#pitPlan` is a read-only operational display (completeness_audit.md L122). Analytics Strategy Lab is not operational (FR-STRAT-06). Shadow undercut is not drawn (completeness_audit.md L123).
- **Gap:** Same as FR-STRAT-06 for an operational studio.
- **Dependencies:** FR-STRAT-06; FR-STRAT-05 if undercut is ever drawn.
- **Milestone:** `pitPlan` preserved at M1
- **Acceptance evidence:** Live: pit plan visible and consistent with Phase 5 during M1. Operational lab: only if approved.
- **Effort:** pending Development Lead estimate (only if operational / drawing work is approved)

---

## Must stay visible (SCOPE_ALIGNMENT §7)

Do not silently remove or forget the following. If any item is technically infeasible or threatens 18 Dec 2026, it must be flagged explicitly with alternatives — not deleted from this list.

| §7 item | Primary FR | Visible on the roadmap? |
| --- | --- | --- |
| ERS monitoring and useful advice | FR-STRAT-03, FR-PRO-04 | Yes — kept visible; advice model after M1 |
| Tyre degradation and fuel prediction | FR-STRAT-02 | Yes — already integrated; live validation + write-up remain |
| Phase 5 live validation | FR-STRAT-01 | Yes — M1 live check and M4 write-up |
| Opponent awareness and traffic intelligence | FR-STRAT-04 | Yes — kept visible; richer radio after M1 |
| Undercut and overcut analysis | FR-STRAT-05 | Yes — shadow exists; proactive-radio wiring after M1, without replacing Phase 5 |
| Pre-race strategy capabilities | FR-STRAT-06, FR-APP-08 | Yes — kept visible; operational promotion needs a further decision vs D01 |
| Reliable database persistence | FR-APP-03 | Yes — parallel, non-audio |
| Complete frontend/backend integration | FR-APP-04 | Yes — M1 then M3 |
| Replay and automated testing | FR-APP-07 | Yes — continuous + M4 |
| A working Windows launcher | FR-APP-01 | Yes — WP-LAUNCH, parallel, must not delay M1 |
| Final application packaging | FR-APP-02 | Yes — WP-PKG, post-live-test + stabilisation |

---

## Implementation sequence (for the roadmap)

Owner milestone order (SCOPE_ALIGNMENT §8), mapped to this file:

1. Integrate the conversational V2 pipeline — FR-CONV-*, FR-PRO-05–07 (V1/BE paths), FR-APP-04, FR-APP-06.
2. First complete live F1 26 voice test — Live-validated evidence for the Essential set; do not slip this for later WPs.
3. Implement and verify missing native-engineer information capabilities — FR-PARITY-* (research already in parallel).
4. Complete essential proactive intelligence and personalization — FR-PRO-01 and P6 refinements, FR-PERS-02–04, plus visible FR-STRAT-03–05 work.
5. Stabilise the integrated software.
6. Package the application — FR-APP-02.
7. Complete final validation before 18 Dec 2026.

The 1 Dec 2026 feature-freeze target remains, with a proposed reassessment checkpoint on 26 Nov 2026 after M1, pending Development Lead estimates and Mathias's confirmation ([MASTER_ROADMAP.md](MASTER_ROADMAP.md)).
