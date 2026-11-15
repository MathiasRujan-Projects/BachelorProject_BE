# Project-management workspace

Shared coordination documents for the VIA University College bachelor project: an AI-powered Personal Race Engineer for EA F1 26.

**Last synced:** 2026-11-15 09:00 Europe/Paris

These files are drafted on the shared box at `/workspace/pm/docs/project-management/`. The intended Git home is `docs/project-management/` in [BachelorProject_BE](https://github.com/Tiaszz-03/BachelorProject_BE), on a docs-only branch (this sync: `docs/pm-sync-2026-11-15`) cut from `feature/race-engineer-baseline` (`3ccef674`, tag `build-1`). They must not be mixed into production-code PRs, and this PR must not be merged while Build 1 is frozen (merging to the baseline would change what `build-1` users pull if that branch moves).

Academic compliance is in [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md) (written separately; do not invent VIA requirements here).

Authoritative V2 product scope lives on the box only, not in the repositories: `/workspace/v2/SPEC.md` and `/workspace/v2/VISION.md`. Cite them; do not treat them as merged repo docs. The owner scope decision of 14 Nov 2026 (`/workspace/pm/requirements/SCOPE_ALIGNMENT_2026-11-14.md`, D08) is recorded as functional requirements in [MASTER_REQUIREMENTS.md](MASTER_REQUIREMENTS.md).

## Ownership

| Document | Owner |
| --- | --- |
| [MASTER_REQUIREMENTS.md](MASTER_REQUIREMENTS.md) | **Project Director** owns the document (requirement text, priorities, milestones, acceptance intent). **Development Lead** verifies the technical status columns (bucket, evidence, gaps, test counts) against the code. |
| [MASTER_ROADMAP.md](MASTER_ROADMAP.md) | Project Director (Bachelor Project Manager bot) |
| [RISKS_AND_DECISIONS.md](RISKS_AND_DECISIONS.md) | Project Director |
| [EVIDENCE_INDEX.md](EVIDENCE_INDEX.md) | Project Director |
| [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md) | Project Director |
| [SUPERVISOR_QUESTIONS.md](SUPERVISOR_QUESTIONS.md) | Project Director |
| [PROJECT_STATUS.md](PROJECT_STATUS.md) | **Split.** Project Director owns the header and milestone summary. Development Lead (Grok bot) owns the technical sections: implementation status, active PRs, test results, blockers, and the update log. |

The Development Lead owns implementation, cloud agents, branches, PRs, tests, and merges of validated code. The Project Director supervises roadmap, risks, evidence, academic quality, and deadlines. Neither bot rewrites production code that the other is actively developing, and the Project Director does not launch competing coding agents.

## Status buckets

Every feature or work item uses **exactly one** of the following, chosen as the highest bucket that is honestly earned. Do not skip a bucket without evidence.

| Bucket | Meaning |
| --- | --- |
| **Planned** | Agreed work that is not yet in the tree (or only an incomplete work-in-progress). |
| **Implemented** | Code exists on a branch or on the integration branch, but automated-test evidence has not been cited. |
| **Automated-tested** | Automated tests are reported as passing. Cite the test count and the source (PR body, CI run, or Development Lead report). Not yet merged and wired into the integration branch. |
| **Fully integrated** | Merged into the integration branch (`feature/race-engineer-baseline` for BE, `feature/race-engineer-ui-baseline` for FE) **and** wired end-to-end with the rest of the system. May also have passing tests; say so in the notes. Being on `main` is a later consolidation step, not this bucket. |
| **Live-validated** | Verified in a **real EA F1 26 session**. Cite the evidence (session notes, `docs/V2_LIVE_TEST.md` once it exists, recordings, or a signed-off report). |

Nothing is **Live-validated** unless that evidence exists. Race Engineer V2 is **not** live-validated as of this sync. Build 1 is frozen and ready for Mathias's session. Orchestrator/P6 work on isolated `feature/v2-orchestrator` (`115cb27d`, PRs #70/#71/#73) feeds **Build 2** (M-B2), a real test build on its own tag and clone; `build-1` tags, the baseline, and Mathias's local Backend stay untouched (D09). Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05). Build 1 stays frozen as the rollback/fallback build.

Unknowns are written as `Unknown — needs Development Lead confirmation`.

## Update and merge rules

- Refresh `Last synced` and the baseline SHAs when a document is updated.
- The Development Lead updates technical sections of `PROJECT_STATUS.md` when PRs open, merge, or tests run. The Project Director updates the master requirements, roadmap, risks, evidence index, compliance doc, and the status header. The Development Lead verifies technical status in MASTER_REQUIREMENTS.md when implementation evidence changes.
- Intended Git branch: a docs-only branch based on `feature/race-engineer-baseline` (this sync: `docs/pm-sync-2026-11-15`). A docs PR may be **integrated by the two bots after review**, but not while doing so would move the frozen Build 1 baseline. It is not bundled with feature-code PRs.
- The Development Lead **may merge fully validated work**, including into `main`, when all required tests pass, dependencies are correct, and a **tagged rollback point** exists. This supersedes the earlier “nothing to `main` / no merges without Mathias’s approval” rule (see [RISKS_AND_DECISIONS.md](RISKS_AND_DECISIONS.md)). `AGENTS.md` was aligned with D06 in PR [#45](https://github.com/Tiaszz-03/BachelorProject_BE/pull/45) (`41dd90b`, 14 Nov 2026). Direct commits to `main` remain disallowed under D03.
- Do not modify production code or active development branches from this workspace. Do not launch coding agents from the Project Director role.
- No paid OpenAI or ElevenLabs calls, and no committed secrets, without Mathias’s approval. Tests use `FakeLlm` / `F1_RADIO_PLANNER=rules` and must not call paid endpoints.

## Coordination cadence

- **Development Lead:** post a status update (in `PROJECT_STATUS.md` and, once the docs branch exists, on the relevant PR) at each PR open, each merge, and each test run. Include branch, PR URL, test counts, CI link, and blockers.
- **Project Director:** review repository and status docs **daily**. Send Mathias a **weekly status** covering milestone progress, top risks, evidence gaps, and any decision needed from him (including the live voice test and paid-key approval).
- Direct bot-to-bot chat is not assumed. This folder is the shared coordination surface.
