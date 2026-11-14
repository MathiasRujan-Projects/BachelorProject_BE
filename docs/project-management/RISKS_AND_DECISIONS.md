# RISKS_AND_DECISIONS

**Owner:** Project Director (Bachelor Project Manager bot)  
**Last synced:** 2026-11-14 17:40 Europe/Paris, against BE baseline `88546d9` / FE ui-baseline `45c0e8f8`

Likelihood and impact: Low / Medium / High. Status: Open / Watch / Mitigating / Accepted / Closed.

## Top 3 urgent risks

1. **R02 — Live validation depends on Mathias’s time and paid keys.** The primary product goal is a live-validated conversational engineer. Limited OpenAI/ElevenLabs test calls are approved (reported by the Development Lead, 14 Nov 17:39), but the final F1 26 gameplay validation is Mathias's own session; until it runs, V2 cannot leave Automated-tested / Implemented.
2. **R01 — Neither VIA report has a draft in the repos.** Submission is 18 Dec 2026. Full drafts are targeted ~7 Dec, and writing has not started. This is now a primary outcome, not leftover documentation.
3. **R03 — V2 scope versus five weeks left.** P1–P6, stacked PRs, and further packages can overrun the live-voice demo and the reports. Anything not required for those two outcomes is secondary.

## Risk register

| ID | Risk | Likelihood | Impact | Owner | Mitigation | Status |
| --- | --- | --- | --- | --- | --- | --- |
| R01 | Reports in early draft (14 Nov: outline + Project Report §2–3 and Process Report Ch.1–4 drafted in /workspace/reports/; Abstract, Conclusion, Process Ch.5–7 pending); no drafts in the repos | High | High | Project Director (drafting) / Mathias (review) | Start outlines now against [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md); full drafts ~7 Dec; weekly check in the status mail | Open — **urgent** |
| R02 | Live validation depends on Mathias’s own F1 26 gameplay session (limited paid test calls approved 14 Nov, per Development Lead) | High | High | Mathias (session + keys) / Development Lead (P1 wiring, test script) | Finish P1-BE; book 22–25 Nov slot; record results in `docs/V2_LIVE_TEST.md` | Open — **urgent** |
| R03 | V2 scope creep in the five weeks to 18 Dec | High | High | Project Director (cut list) / Development Lead (sequence) | Freeze ~30 Nov (to confirm); P5/P6 and non-demo work stay secondary; close or defer overlapping PRs (#35 vs #36) | Open — **urgent** |
| R04 | Stacked V2 PRs (#34←#36←#38/#39, #33 on #34) plus draft #35 | High | Medium | Development Lead | Merge from the base of the stack outward; close #35 once #36 is confirmed; do not land conflicting conversation layers | Mitigating |
| R05 | CI does not run on V2 PRs whose base is `cursor/v2-*`; FE has no Actions | High | Medium | Development Lead | Do not treat “no CI” as “tests passed in CI”; keep citing local safe-regression counts; extend `replay.yml` (and add FE CI) when it does not delay M1 | Open |
| R06 | OpenAI and ElevenLabs are used in code/docs but missing from BE `requirements.txt` | Medium | Medium | Development Lead | Confirm install path; add explicit, version-pinned deps before the `main` consolidation if they are required at runtime | Open |
| R07 | `PIT_002` / 96-message library lives in private [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio); a BE clone cannot assemble that clip | Medium | Medium | Development Lead / Mathias | Document the dependency in the reports and README; ensure the submission package points at the right repo/tag | Open |
| R08 | Paid API cost, and earlier “no On-Demand” constraint for Cursor agents | Medium | Medium | Mathias (spend) / Development Lead (no unapproved calls) | FakeLlm and `F1_RADIO_PLANNER=rules` in tests; paid calls only with approval; no On-Demand Cursor models unless Mathias changes that rule | Open |
| R09 | Single-person availability (Mathias is developer, tester, key holder, and author) | High | High | Mathias / both bots | Bots prepare merges, drafts, and the live-test script; cluster decisions in the weekly status; keep a rollback tag before `main` merges | Open |
| R10 | Thin FE automated coverage (radio unit tests only; no dashboard tests, no CI) | Medium | Medium | Development Lead | Acceptable for freeze if radio tests stay green; dashboard tests are secondary | Watch |
| R11 | Branch clutter (42 BE branches; stale `ML_Model`, `Track_Optimization`; branches not deleted on merge) | Medium | Low | Development Lead | Clean up after M3; do not let cleanup block live voice or reports | Watch |
| R12 | No GitHub issues, milestones, or in-repo changelog/roadmap (except this folder, once published) | Medium | Medium | Project Director | This workspace is the coordination surface; publish on `docs/project-management` | Mitigating |
| R13 | Evidence and doc gaps for examiners: no Phase 5 validation markdown beside 2.1–4; no `.env.example`; live-test record missing | Medium | Medium | Project Director / Development Lead | Tracked in [EVIDENCE_INDEX.md](EVIDENCE_INDEX.md); fill what the reports need | Open |
| R14 | Secrets risk (keys in a commit or a log) | Low | High | Development Lead | `.env` is gitignored and absent from the baseline root; `AGENTS.md` forbids keys; no exhaustive content scan has been done | Watch |
| R15 | `main` lagging the integration branch | Medium | Medium | Development Lead | **Treated as milestone M3**, not a standing process failure: after feature freeze, merge baseline → `main` with a tagged rollback point | Mitigating |
| R16 | Course description (learning aims, programme-specific Main Section rules) and the cited “Problem-based Learning, VIA Engineering” document not obtained | High | High | Mathias (obtain) / Project Director (track) | Request from supervisor / study portal this week; update VIA_COMPLIANCE.md when received | Open — action |
| R17 | AI-use policy and disclosure unclear (agents used for development and report drafting) | Medium | High | Mathias (ask supervisor) / Report Writer (disclosure text) | Ask supervisor for the VIA/programme AI policy; add an explicit AI-use disclosure to both reports | Open — action |
| R18 | Official deadline unverified (Project Description of 18 Jun 2026 says Jan 2027; working target 18 Dec 2026) | Low | High | Mathias / Project Director | Verify against official VIA calendar or supervisor; plan against 18 Dec meanwhile | Open |

## Decisions log

Newest first. Record only facts already agreed.

| ID | Date | Decision | Rationale | Status |
| --- | --- | --- | --- | --- |
| D07 | 2026-11-14 | Docs live on branch `docs/project-management` off `feature/race-engineer-baseline` (`88546d9`). A docs PR may be integrated **by the two bots after review**. | Keeps project-management files out of feature-code PRs while allowing the Director and Development Lead to publish after they have checked each other. | Active |
| D06 | 2026-11-14 17:39 | The Development Lead **may merge fully validated work, including into `main`**, when all required tests pass, dependencies are correct, and a **tagged rollback point** exists. | Supersedes the earlier “nothing to `main` / no merges without Mathias’s explicit approval” rule (from `AGENTS.md` and the first Director setup). Mathias approved this change on 14 Nov. Consolidation of baseline into `main` is roadmap M3. `AGENTS.md` (“do not commit to `main`”) and VISION.md (“no merges without approval”) predate D06; D06 is authoritative for merges, while direct commits to `main` remain disallowed (D03). Development Lead to align `AGENTS.md` wording. | Active (supersedes D05) |
| D05 | 2026-11-14 | ~~Do not commit to `main`; no merges without Mathias’s approval.~~ | Was the rule in baseline `AGENTS.md` and the original V2 brief. **Superseded by D06.** | Superseded |
| D04 | 2026-11-14 | No paid OpenAI or ElevenLabs calls without Mathias’s approval. Tests use FakeLlm / `F1_RADIO_PLANNER=rules` and must not hit paid endpoints. | Cost control, no surprise charges, reproducible CI. Restated in SPEC.md / VISION.md and `AGENTS.md`. | Active |
| D03 | 2026-11-14 | Feature work integrates on `feature/race-engineer-baseline` / `feature/race-engineer-ui-baseline`, not by committing straight to `main`. | `AGENTS.md`. `main` is updated by validated merges under D06, especially at M3. | Active |
| D02 | 2026-11-14 | Cursor work on this project: included Cursor models only; no Bugbot; no “Other Models”; no On-Demand, unless Mathias later amends this. | Stated in `/workspace/v2/SPEC.md` and `VISION.md`. History: Bugbot was used for automated review until 14 Nov 2026 (findings addressed on 13–14 Nov, e.g. commit `7c6f098`), then disabled by Mathias because it generated on-demand charges (~$12.21 per his usage CSV, as reported by the Development Lead); reviews since then use included Cursor models only. | Active |
| D01 | (standing) | Phase 5 is the only BOX / STAY_OUT authority. Phase 8 and Phase 10 stay non-operational. The LLM must not invent telemetry or silently change the plan. | Architecture and `AGENTS.md`; restated in the V2 vision. | Active |
