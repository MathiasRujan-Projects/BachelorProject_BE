# VIA Compliance Checklist — Project Report and Process Report

Owner: Project Director (Bachelor Project Manager bot). Last synced: 2026-11-14, Europe/Paris.

This checklist is based **strictly** on the four official VIA University College documents listed in Section 1. Every requirement cites its source document and section or page. Nothing is invented. Project context is used only in the **Evidence needed** column and in clearly marked notes; it is not treated as an official VIA rule.

**Project context (for Evidence needed only, not an official source):** Software Technology Engineering bachelor project at VIA University College. System: AI-powered Personal Race Engineer for EA F1 26 (UDP telemetry, machine-learning predictions, tyre degradation, Phase 5 pit strategy, opponent analysis, OpenAI-powered conversation, ElevenLabs TTS, push-to-talk / intelligent radio). Intended submission date stated by the student: 18 December 2026. That date does **not** appear in the four official documents.

**Status key:** all items are `Not started` at first setup of this checklist. Owner of this checklist is the Project Director. Technical artefacts used as evidence are produced by the Development Lead; the Project Director tracks whether the reports and evidence satisfy the official requirements.

---

## 1. Sources

| ID | Document | File examined | Version / identity as stated in the document | Notes |
| --- | --- | --- | --- | --- |
| PR-GL | VIA Engineering Guidelines – Project Report | `sources/VIA_Engineering_Guidelines_Project_Report.txt` (extracted with `pdftotext -layout` from the official PDF) | Version: 2024. Responsible: mivi@via.dk. Cover: Semester and Bachelor Projects — Project documentation. Guideline 3 of 3 (Project Description, Process Report, Project Report). | Pagination cited below is the printed page number in the PDF footer (roman i–ii for front matter; arabic 1–6 for the body). |
| PO-GL | VIA Engineering Guidelines – Process Report | `sources/VIA_Engineering_Guidelines_Process_Report.txt` (extracted with `pdftotext -layout` from the official PDF) | Version: 2024. Responsible: mwa@via.dk. Cover: Semester and Bachelor Projects — Project documentation. Guideline 2 of 3. | Pagination cited below is the printed page number in the PDF footer (roman i–ii; arabic 1–4). |
| PR-TPL | Project Report Microsoft Word template | `sources/Project_Report_template.txt` and `sources/Project_Report_template_body.txt` (extracted with python-docx, including headings, tables, headers/footers, content controls, footnotes and comments) | Author in file properties: Michael Viuff (MIVI@via.dk). Created 2024-07-08. No Word comments (`word/comments.xml` absent). | Official chapter placeholders and title-page fields. Instructional text appears in italics, in square brackets, and in red (“For more information, see …”). |
| PO-TPL | Process Report Microsoft Word template | `sources/Process_Report_template.txt` and `sources/Process_Report_template_body.txt` (same extraction method) | Author in file properties: Michael Viuff (MIVI@via.dk). Created 2024-07-08. Last modified 2026-09-19 by Mathias Rujan (344681). No Word comments. | Official Heading 1 chapters and title-page fields match the guideline. **Chapter 1 already contains student draft text and unofficial sub-headings 1.1–1.6.** Chapters 2–8 still have the official placeholders. Those 1.1–1.6 headings are **not** official template headings. |

Both guidelines state that they are part of a set of guidelines for project work in VIA Engineering, that more information is in the document **“Problem-based Learning, VIA Engineering”**, that **applying these guidelines is mandatory** for documentation of project work at VIA Engineering, and that **a Microsoft Word template is available for use**. (PR-GL, About this document, p. 1; PO-GL, About this document, p. 1.) PR-GL p. 1 also states: “The formalities presented here are valid across all of VIA Engineering and describe requirements for the Project Descriptions, and Project and Process Reports.” The PBL document and the Project Description guideline (Guideline 1) were **not** among the four files provided.

---

## 2. Project Report requirements

Required chapter order is taken from PR-GL Content (p. ii) and sections 1–6 (pp. 3–6), and is the same order as the official Word template (PR-TPL). All claims in the report must be supported by appropriate evidence and references (PR-GL, Content and purpose, p. 2). The report must use formal academic writing and focus on the technical and analytical aspects of the project; unlike the Process Report, it is not reflective and subjective (PR-GL, Content and purpose, p. 2). The guideline structure is intended to follow IMRAD (Introduction, Methods, Results, and Discussion) (PR-GL, Content and purpose, p. 2).

| Requirement | Source | Status | Owner | Evidence needed |
| --- | --- | --- | --- | --- |
| Apply these VIA Engineering guidelines; their use is mandatory for documentation of project work at VIA Engineering. | PR-GL, About this document, p. 1 | Not started | Project Director | Completed Project Report that follows the chapter structure and content rules below; confirmation that any programme-specific additions were agreed with the supervisor. |
| Use the official Microsoft Word template (available for use). | PR-GL, About this document, p. 1; PR-TPL (entire template) | Not started | Project Director | Project Report drafted in (or clearly conforming to) the official template, including title-page fields, header and chapter headings. |
| Write the Project Report as an objective, formal academic document that communicates the project’s objectives, methods, results and their significance to a target audience, and that documents outcomes and results of the semester or bachelor project. | PR-GL, Content and purpose, p. 2 | Not started | Project Director | Full draft in academic register (no first-person anecdotal tone in this report). Maps objectives, methods, results and significance for the Personal Race Engineer (UDP telemetry through radio communication). |
| Support all claims with appropriate evidence and references. | PR-GL, Content and purpose, p. 2 | Not started | Project Director | In-text citations plus evidence index entries: ML evaluation metrics, replay/test results, live-session validation, and references for methods and prior work. |
| Follow the IMRAD structure, as ensured by the chapter structure in these guidelines (Introduction, Methods, Results, Discussion). | PR-GL, Content and purpose, p. 2 | Not started | Project Director | Main Section actually contains Methods and Results (and project activities) so that IMRAD is complete together with Introduction and Discussion. |
| **Title page — fill all official placeholders:** Title of the Project; Name(s) of student(s), student number(s); Name of supervisor(s); Number of characters; Study program; Semester; Date. Header text: “[Title of the Project] – Project Report”. Include a table of contents. | PR-TPL, title page and header | Not started | Project Director | Completed title page. Study program: Software Technology Engineering. Character count filled once the text is final (no official limit is stated in these documents — see Section 6). |
| **1. Abstract (required section, first chapter).** A shortened version of the report that contains all information necessary for the reader to determine: (1) the aims and objectives of the project; (2) the main technical choices; (3) the results. Write carefully and succinctly. Although it appears first, most writers write the abstract last. | PR-GL, §1 Abstract, p. 3 | Not started | Project Director | Abstract covering aims (AI Personal Race Engineer for EA F1 26), main technical choices (UDP telemetry, ML predictions, tyre degradation, Phase 5 pit strategy, opponent analysis, OpenAI conversation, ElevenLabs TTS, push-to-talk radio), and results once they exist. Written after the other chapters. |
| **Abstract formatting (template):** the entire Abstract chapter should be in italics. Placeholder: “[Insert your text here. The entire chapter should be in italics]”. | PR-TPL, heading “Abstract” and instructional text | Not started | Project Director | Abstract chapter set in italics in the Word template; official red instructional sentence removed in the final version. |
| **2. Introduction (required section).** Begin with a detailed introduction that sets the stage for the project. It should include, **at a minimum**, the problem statement from the Project Description, and could include other sections as well. | PR-GL, §2 Introduction, p. 3 | Not started | Project Director | Introduction that quotes or clearly restates the official problem statement from the Project Description (PTE / Personal Race Engineer for EA F1 telemetry and real-time decision support). |
| Provide necessary background information and the rationale for the project. Parts of the “Problem Domain”, or parts of it, from the Project Description may be reused. Mention any relevant theories, frameworks, or previous studies that underpin the project. | PR-GL, §2 Introduction, p. 3 | Not started | Project Director | Background on sim-racing telemetry, race-engineer decision support, ML for performance/tyre/strategy prediction, and cited prior work/theories/frameworks. Reuse of approved Problem Domain text where applicable. |
| Explain why the project is important both academically and in a real-world context. Highlight significance in a broader perspective by integrating factors such as environmental, social, economic, and technological aspects (a holistic approach). | PR-GL, §2 Introduction, p. 3 | Not started | Project Director | Explicit academic rationale (software technology / ML / real-time systems) and real-world rationale (driver decision support under time pressure). Holistic discussion of environmental, social, economic and technological aspects as required by this paragraph — not omitted. |
| **3. Main Section (required section; core of the report).** Detail the work carried out. Comprehensively document the key activities, methodologies, and outcomes of the project. | PR-GL, §3 Main Section, p. 3 | Not started | Project Director | Main Section covering the implemented stack (telemetry ingestion, ML, tyre degradation, Phase 5 pit strategy, opponent analysis, conversation, TTS, radio) and its outcomes, with programme-specific structure confirmed with the supervisor (see next row). |
| **Programme-specific Main Section rules:** “Different programmes might have different requirements for how this section should be completed. Always consult your supervisor and refer to the course description and/or course materials.” In general, the section will encompass Methods, Project activities, and Results (as specified in the following rows). | PR-GL, §3 Main Section, p. 4 | Not started | Project Director | Written confirmation from the supervisor (and a note of the relevant course-description requirements) on the required Main Section sub-structure for Software Technology Engineering. Course description was not among the four official files. |
| **Methods.** Indicate the methods or approaches used to develop the solution. Explain why they were chosen and how they were applied in the project. | PR-GL, §3 Main Section — Methods, p. 4 | Not started | Project Director | Method chapter: why UDP telemetry, chosen ML approaches, tyre-degradation and pit-strategy methods, evaluation (replay vs live), radio/LLM/TTS integration; how each was applied. |
| Methods for gathering knowledge may include: review of existing literature and previous projects; investigation of current solutions; data collection through measurements, tests, or surveys; conversations with professionals who provide knowledge and data. | PR-GL, §3 Main Section — Methods, p. 4 (list of possible methods, not an obligation to use every item) | Not started | Project Director | Document which of these knowledge-gathering methods were actually used (literature, existing overlays/tools, telemetry measurements and tests, any professional input) and cite them. Do not invent unused methods. |
| Methods for analysis, design/construction, and testing may include: application of theory, technologies, standards, and tools; experiments; simulation; physical models and prototypes. | PR-GL, §3 Main Section — Methods, p. 4 (list of possible methods) | Not started | Project Director | Document analysis/design/test methods actually used (e.g. application of telemetry protocol and ML techniques, experiments, simulation or synthetic UDP harness, software prototype). Link to test and replay evidence. |
| **Project activities.** Specify the main activities involved in the project (from data collection and analysis to construction or programming, depending on the project’s nature and discipline). Describe the activities clearly, indicating their purposes and how they contribute to the project’s goals. | PR-GL, §3 Main Section — Project activities, p. 4 | Not started | Project Director | Clear activity account: telemetry collection and processing, feature engineering, model training and evaluation, strategy/tyre/opponent modules, voice/radio stack, front-end/back-end construction, and testing — each tied to project goals. |
| **Results.** Present the project’s results or deliverables. Describe what was produced, discovered, or concluded, and support the results with data, drawings, programs, models, constructions, plans, or similar materials. | PR-GL, §3 Main Section — Results, pp. 4–5 | Not started | Project Director | Results supported by concrete artefacts: working system / repositories, ML evaluation figures, replay validations, live-testing evidence, screenshots or diagrams as needed. Distinguish implemented, tested, live-validated and still-planned features; planned work is not a result. |
| **Ethical aspects (in the Main Section / results context).** Describe ethical considerations, including how negative impacts from the project on the environment and involved parties are minimized, and, if relevant, how consent for data collection and other activities was obtained. | PR-GL, §3 Main Section — Results / ethical aspects, pp. 4–5 | Not started | Project Director | Written ethical discussion: game/telemetry and any driver data, consent where relevant, effects on involved parties, and any environmental impact minimization. Confirm with supervisor whether further programme ethics rules apply. |
| **Template note for the Main Section:** “You may introduce new sub-chapters, or change the numbering of the next chapters.” | PR-TPL, instructional text under “Main section” | Not started | Project Director | Sub-chapters (Methods, Project activities, Results, ethics, and any programme-required headings) inserted under Main Section; subsequent official chapters remain present even if numbering is adjusted. |
| **4. Discussion (required section).** Interpret the results. Examine how they align with initial hypotheses, expectations, and the overall objectives of the project. Consider whether outcomes were anticipated or surprising, and discuss potential reasons. | PR-GL, §4 Discussion, p. 5 | Not started | Project Director | Discussion that compares actual ML, strategy and live-radio results with the stated objectives and expectations (including surprises such as protocol, latency or model-performance issues). |
| Discuss the implications of the findings: significance, any advancements or new insights, how the work adds to the existing body of knowledge, and what future research might build upon it. | PR-GL, §4 Discussion, p. 5 | Not started | Project Director | Implications section tied to prior work cited in the Introduction, plus open research questions (e.g. generalisation of models, live vs replay performance). |
| Be critical of the results: evaluate validity and reliability; assess strengths and weaknesses; consider alternative explanations or interpretations of the data. | PR-GL, §4 Discussion, p. 5 | Not started | Project Director | Critical evaluation of ML metrics, test design, replay vs live validity, and reliability of telemetry-derived features. Alternative explanations addressed. |
| Include **only objective aspects** in this chapter. Reserve subjective discussions for the Process Report. Maintain an objective tone; focus on factual, evidence-based analysis, avoiding personal opinions or anecdotes. | PR-GL, §4 Discussion, p. 5 | Not started | Project Director | Review pass that moves personal/process reflection out of the Project Report and into the Process Report. |
| Consider the limitations of the study and their potential impact on the results. Acknowledge constraints or weaknesses in methodology, data, or scope that could affect validity or generalizability. Discuss how these limitations might influence interpretation, and suggest how future research could address them. | PR-GL, §4 Discussion, p. 5 | Not started | Project Director | Explicit limitations: game-telemetry vs real-car data, sample size of sessions, F1 25 vs F1 26 protocol differences if any, model scope, live-validation coverage. |
| **5. Conclusion and Recommendations (required section).** Conclude by summarizing the main findings and their broader implications. Briefly recap the key results and what they signify. Provide recommendations based on the findings, which could be directed at potential future research or practical implementations. | PR-GL, §5 Conclusion and Recommendations, p. 5 | Not started | Project Director | Short recap of validated findings (not a repeat of the whole Main Section) plus recommendations for future research and/or practical use of the race-engineer system. |
| **6. References (required section).** Supply references to all sources used in the report; use the **APA standard**. | PR-GL, §6 References, p. 6 | Not started | Project Director | Complete APA reference list matching every in-text citation (literature, APIs/protocols, tools, prior projects). APA edition is not specified in these documents — see Section 6. |

---

## 3. Process Report requirements

Required chapter order is taken from PO-GL Content (p. ii) and sections 1–8 (pp. 3–4), and is the same order as the official Word template (PO-TPL). In contrast to the Project Report, the Process Report is to be written in a more conversational manner, using first-person pronouns and subjective writing (PO-GL, Content and purpose, p. 2).

| Requirement | Source | Status | Owner | Evidence needed |
| --- | --- | --- | --- | --- |
| Applying these guidelines is mandatory in documentation of project work at VIA Engineering. Use the available Microsoft Word template. | PO-GL, About this document, p. 1; PO-TPL (entire template) | Not started | Project Director | Process Report drafted in (or clearly conforming to) the official template, with all eight official chapters present. |
| The Process Report must document: the process of the project work and reflections; the learning process; evaluation of methods and used tools; cooperation issues, planning, and execution. It may also include reflections on the project work from the initiation phase to completion. | PO-GL, Content and purpose, p. 2 | Not started | Project Director | A process narrative covering initiation through completion (or current close-out), method/tool evaluation, planning/execution, and learning — based on actual process data, not reconstructed after the fact only. |
| Write in a conversational manner using first-person pronouns and subjective writing. Reflections should be a personal response to situations, methods, or decisions in the project, and an opportunity to highlight learning outcomes. | PO-GL, Content and purpose, p. 2 | Not started | Project Director | First-person reflective chapters (distinct in tone from the Project Report). Learning outcomes made explicit. |
| Constructive criticism may be included, but personal and unsubstantiated criticism should be avoided. Be aware that the content is accessible to the entire group, the supervisor, and the examiner. | PO-GL, Content and purpose, p. 2 | Not started | Project Director | Review pass for tone. If this is a solo project, confirm with the supervisor how “entire group” chapters are to be handled (see Section 6). |
| Refer to the relevant course description when deciding what to include. Ensure that the relevant learning aims of the current project are included. | PO-GL, Content and purpose, p. 2 | Not started | Project Director | Course description / bachelor learning aims excerpted and explicitly addressed in the Process Report. The course description was not among the four official files — obtain it and confirm with the supervisor. |
| **Title page — fill all official placeholders:** Title of the Project; Name(s) of student(s), student number(s); Name of supervisor(s); Number of characters; Study program; Semester; Date. Header text: “[Title of the Project] – Process Report”. Include a table of contents. | PO-TPL, title page and header | Not started | Project Director | Completed title page and character count (no official limit is stated in these documents — see Section 6). |
| **1. Introduction (required section).** Introduce the project and the motivation for the technical theme and the PBL learning environment. Provide an overall factual description of the process and progress based on data from sources such as logbooks and meeting minutes. | PO-GL, §1 Introduction, p. 3 | Not started | Project Director | Introduction that states motivation for the race-engineer / PBL setting **and** a factual process/progress overview sourced from logbooks, meeting minutes, or equivalent process records. (The attached template already contains student draft text under unofficial sub-headings 1.1–1.6; it must still meet this official content rule, including process data.) |
| **2. Group Work (required section).** Describe how each person has contributed to the group work. Include personal profiles and cultural backgrounds, and provide examples from cooperation to illustrate group members’ profile. | PO-GL, §2 Group Work, p. 3 | Not started | Project Director | Contribution description, profiles and cooperation examples — **or**, if this bachelor project is individual, written supervisor confirmation of how this mandatory chapter should be adapted (not specified in these documents; see Section 6). |
| Also include reflections on team dynamics, conflict resolution, team types, team roles, and social loafing **if relevant**. Check the course description for clarification on relevant learning aims. Consider how to document the ability to independently take part in professional and interdisciplinary collaboration with a professional approach. | PO-GL, §2 Group Work, p. 3 | Not started | Project Director | Reflections mapped to the relevant learning aims. If collaboration was with a supervisor, Development Lead bot, or external parties rather than a student group, record that only after supervisor guidance. |
| **3. Project Initiation (required section).** Comment and reflect on the elements that are part of the first stage of the project. This may include reflections on, but not limited to, problem domain choice, problem statement, or time schedule. Consider, among other things, relevant ethical perspectives related to the chosen problem area. | PO-GL, §3 Project Initiation, p. 3 | Not started | Project Director | Initiation reflections: why this problem domain (sim-racing race engineer), how the problem statement was formed, and the time schedule toward submission. Ethical perspectives on the problem area (telemetry/data, game use, advice to a driver). |
| **4. Project Execution (required section).** Describe and reflect on the project’s progress and execution, including reflections on methods and project results. Consider how to document the ability to understand and reflect on theories, method and practice. | PO-GL, §4 Project Execution, p. 3 | Not started | Project Director | Execution narrative: planning vs actual progress, method and tool evaluation (UDP stack, ML pipeline, testing/replay, voice/radio), and reflection on results — complementary to, not a copy of, the Project Report’s objective results chapter. |
| **5. Personal Reflections (required section).** Each group member **must** individually reflect on their learning outcomes from the project work, collaboration, and in a problem-based learning context. | PO-GL, §5 Personal Reflections, p. 4 | Not started | Project Director | An individual reflection chapter by the student on learning outcomes from the work, collaboration, and PBL. If there is only one student, this is still a required individual reflection; multi-member signing is not specified. |
| Focus on own contribution; interpret and explain with reference to valid and reliable sources; and “reflect forward”, i.e. define future action. Consider how to document the ability to identify own learning needs and to organize own learning in different learning environments. | PO-GL, §5 Personal Reflections, p. 4 | Not started | Project Director | Reflection that is source-supported (not only anecdote), states own contribution, identifies learning needs, and defines future actions. |
| **6. Reflect on Supervision (required section).** This chapter **must** reflect on how to establish and contribute to a successful relationship with the supervisor from a student’s perspective. Discuss how supervision affected or changed the project, and what will be done more or less of in future projects to benefit from supervision. Consider how to document constructive engagement in the supervision process. | PO-GL, §6 Reflect on Supervision, p. 4 | Not started | Project Director | Supervision reflection based on actual supervision meetings/feedback (dates, changes to scope or method that resulted). Evidence: meeting notes or equivalent. Avoid unsubstantiated criticism (PO-GL p. 2). |
| **7. Conclusion (required section).** Provide a **group summary** on what to do and not to do in group work, including a **list of recommendations**. Consider how to document the ability to manage complex and development-oriented situations in study or work contexts. | PO-GL, §7 Conclusion, p. 4 | Not started | Project Director | Closing summary plus an explicit list of recommendations on group/project work practice. If the project is individual, confirm with the supervisor how “group summary” and “group work” should be interpreted (see Section 6). |
| **8. References (required section).** Supply references to all sources used in the report. Use the **APA standard**. | PO-GL, §8 References, p. 4 | Not started | Project Director | APA list for sources actually used in the Process Report (PBL/method literature, course description if cited, logbook-derived claims that rely on external sources, etc.). |

---

## 4. Template structure

Headings and placeholders below are taken from the official Word templates as extracted. Instructional text in the templates is included because the task requires comment/instruction text to be recorded. Red template sentences pointing at the guidelines are instructions, not body content to keep in the submitted report.

### 4.1 Project Report template (PR-TPL)

Observed page setup in the official file (not stated as a rule in PR-GL): A4 (210 mm × 297 mm); margins left/right/bottom 30 mm, top 20 mm.

**Running header:** `[Title of the Project] – Project Report`

**Title page fields (in this order):**

1. `[Title of the Project] – Project Report`
2. `[Name(s) of student(s), student number(s)]`
3. `[Name of supervisor(s)]`
4. `[Number of characters]`
5. `[Study program]`
6. `[Semester]`
7. `[Date]`
8. `Table of content` (automatic TOC field listing the six chapters)

**Official Heading 1 chapters, in order, with instructional text as written in the template:**

1. **Abstract** — “[Insert your text here. The entire chapter should be in italics]” — “For more information, see “Guidelines - Project Report”.”
2. **Introduction** — “[Insert your text here]” — “For more information, see “Guidelines - Project Report”.”
3. **Main section** — “[Insert your text here. You may introduce new sub-chapters, or change the numbering of the next chapters]” — “For more information, see “Guidelines - Project Report”.”
4. **Discussion** — “[Insert your text here]” — “For more information, see “Guidelines - Project Report”.”
5. **Conclusion and Recommendations** — “[Insert your text here]” — “For more information, see “Guidelines - Project Report”.”
6. **References** — “[Insert your text here]” — “For more information, see “Guidelines - Project Report”.”

No Appendix heading, no list of figures/tables, and no Word comments are present in this template. The first-page header still reads “Project Description Guideline - VIA Engineering Guidelines” (leftover label in the template file; not a content requirement).

### 4.2 Process Report template (PO-TPL)

Observed page setup is the same as the Project Report template (A4; margins left/right/bottom 30 mm, top 20 mm). This is a template property, not a rule stated in PO-GL.

**Running header:** `[Title of the Project] – Process Report`

**Title page fields (in this order):** same seven placeholders as the Project Report, with the title line `[Title of the Project] – Process Report`, then `Table of content` (automatic TOC listing the eight official chapters).

**Official Heading 1 chapters, in order:**

1. **Introduction**
2. **Group Work** — official placeholder still present: “[Insert your text here]” — “For more information, see “Guidelines - Process Report”.”
3. **Project Initiation** — same official placeholders.
4. **Project Execution** — same official placeholders.
5. **Personal Reflections** — same official placeholders.
6. **Reflect on Supervision** — same official placeholders.
7. **Conclusion** — same official placeholders.
8. **References** — same official placeholders.

**Non-official content already in the attached file (not part of the blank official template structure):** under **Introduction**, student-written body text and these unofficial sub-headings appear:

- 1.1 Motivation and official objective
- 1.2 Why this problem is not “just a model”
- 1.3 Scope of this document relative to the project description
- 1.4 Research questions
- 1.5 Contributions (current)
- 1.6 Thesis structure

Those six sub-headings are **not** prescribed by PO-GL or by the official Heading 1 list. They may be kept or revised, but Chapter 1 must still satisfy PO-GL §1 (motivation for the technical theme and the PBL learning environment; factual process and progress based on data such as logbooks and meeting minutes). The first-page header likewise still reads “Project Description Guideline - VIA Engineering Guidelines”.

---

## 5. Submission rules stated in the official documents

Only rules that are actually stated in the four documents are listed here.

| Topic | What the official documents state | Source |
| --- | --- | --- |
| Obligation to follow the guidelines | Applying these guidelines is mandatory for documentation of project work at VIA Engineering. Formalities are valid across all of VIA Engineering and describe requirements for the Project Descriptions, and Project and Process Reports. | PR-GL, About this document, p. 1; PO-GL, About this document, p. 1 |
| Template | A Microsoft Word template is available for use. Title-page fields, headers and chapter headings are defined in the templates (see Section 4). | PR-GL p. 1; PO-GL p. 1; PR-TPL; PO-TPL |
| Character count field | Both templates include a title-page placeholder `[Number of characters]`. | PR-TPL; PO-TPL |
| Referencing | Both reports must supply references to all sources used and must use the APA standard. | PR-GL, §6, p. 6; PO-GL, §8, p. 4 |
| Abstract presentation | The entire Abstract chapter should be in italics (template instruction). | PR-TPL, Abstract instructional text |
| Main Section flexibility | New sub-chapters may be introduced under the Main Section, and numbering of the following chapters may be changed. | PR-TPL, Main section instructional text |
| Programme / course rules | Project Report Main Section: always consult the supervisor and refer to the course description and/or course materials. Process Report: refer to the relevant course description and include the relevant learning aims. | PR-GL, §3, p. 4; PO-GL, Content and purpose, p. 2, and §2, p. 3 |
| Audience of the Process Report | Content is accessible to the entire group, the supervisor, and the examiner. | PO-GL, Content and purpose, p. 2 |
| Related official document (not attached) | Further information is in “Problem-based Learning, VIA Engineering”. | PR-GL p. 1; PO-GL p. 1 |

The four official documents do **not** state a submission deadline, a page or character limit, a required export format (for example PDF versus Word), a submission channel, appendix or attachment rules, late-submission rules, or printing/binding rules. Those items are listed as unspecified in Section 6 rather than as requirements.

---

## 6. Not specified in official docs — confirm with supervisor

The following items are left unspecified by the four official documents. They must **not** be treated as settled requirements until confirmed with the supervisor (and, where the guidelines themselves already say so, against the course description and/or course materials).

- **Submission deadline** — not specified in official docs — confirm with supervisor **and the official VIA calendar** (tracked, owner: Project Director; status: open). Current working target is 18 December 2026 (stated by Mathias). Note: the original Project Description submitted 18 June 2026 (`/workspace/reports/sources/Project_Description_2026-06-18.pdf`) names January 2027; Mathias says that was his own planning error, not a VIA change. Until verified, plan against 18 December 2026.
- **Page limit** — not specified in official docs — confirm with supervisor.
- **Character limit** (the templates require the number of characters to be stated, but give no maximum or minimum, and do not say whether the title page, table of contents, or reference list count) — not specified in official docs — confirm with supervisor.
- **Submission file format** (Word versus PDF or both) — not specified in official docs — confirm with supervisor.
- **Where and how to submit**, number of copies, late-submission or extension rules — not specified in official docs — confirm with supervisor.
- **Appendices** (whether allowed or required; what may go in them; whether they count toward any character or page limit) — not specified in official docs — confirm with supervisor. Neither guideline nor template contains an Appendix heading.
- **Attachments** (source code, datasets, ML evaluation artefacts, replay files, live-test recordings, repositories) — not specified in official docs — confirm with supervisor.
- **Language of the reports** — not specified in official docs — confirm with supervisor. (The provided guidelines and templates are in English, but they do not explicitly mandate English.)
- **APA edition** (for example 6th or 7th) and any local VIA reference-style sheet — not specified in official docs — confirm with supervisor.
- **Typography, line spacing, font family and font size** — not specified as rules in the guidelines. The Word templates implement A4 pages and the margins recorded in Section 4; confirm whether those template settings are mandatory.
- **Programme-specific Main Section structure and any additional Project Report requirements** — PR-GL §3 p. 4 defers this to the supervisor and the course description / course materials, which were not among the four files — confirm with supervisor.
- **Relevant learning aims to include in the Process Report** — PO-GL p. 2 and §2 p. 3 require the course description; it was not among the four files — confirm with supervisor and obtain the course description.
- **How a solo / individual bachelor project should treat Group Work, “each group member”, and the “group summary” in the Process Report conclusion** — the official Process Report guideline is written in group terms (PO-GL §§2, 5 and 7) but does not say what to do if there is only one student — not specified in official docs — confirm with supervisor.
- **Whether the Project Description (Guideline 1) must be resubmitted with these reports, and whether problem-statement text must be copied verbatim** — PR-GL §2 requires the Introduction to include at least the problem statement from the Project Description, but does not define submission packaging — confirm with supervisor.
- **Contents and status of the related document “Problem-based Learning, VIA Engineering”** — cited by both guidelines, not attached — obtain the document and confirm any extra mandatory rules with the supervisor.
- **Assessment weighting, examiner criteria, confidentiality / third-party IP (for example EA game assets or telemetry protocol text), and permitted use of AI tools in writing the reports** — not specified in official docs — confirm with supervisor.
- **Ethics or consent procedures beyond the paragraph in PR-GL §3 pp. 4–5 and the initiation ethics prompt in PO-GL §3 p. 3** — not specified in official docs — confirm with supervisor.

---

## Document control

- Owned by the Project Director. Technical evidence referenced in the Evidence needed column is to be supplied or pointed to by the Development Lead (implementation, tests, ML evaluation, live validation) without changing this requirements list.
- Do not add purported VIA requirements to this file unless they come from official documents, the course description, or written supervisor instruction, and then cite that new source explicitly.
