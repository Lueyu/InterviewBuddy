# verify.ps1 coverage migration (2026-12-13)

All **35** previous required cases remain required. No CI files, gates, thresholds or assertions are disabled. Removed source files are replaced by tests against current components; genuine product failures stay failed. No artificial failing checks are created for retired DOM wrappers.

| Previous guarantee | Current target / exact mapping |
| --- | --- |
| Frozen question/rubric/answer controls grading | Existing `test_core_scoring.py::test_frozen_question_rubric_and_answer_control_scoring` |
| Open question fails closed without a configured judge | Existing `test_open_question_fails_closed_without_model`; old `_and_warms_configuration` name was removed upstream. This tests no invented score, not obsolete cache warming |
| Zero remains an observation but domain unknown; canonical deduplication; imports not mastery; failed breakdown not zero (4) | Existing same-named core scoring regressions |
| Personal default/export scope, unknown vs zero, coverage wording, failed submission preservation, atomic revisions, explicit exam identity, concurrent request identity (8) | Existing same-named `core-loop.test.mjs` regressions |
| Dashboard never substitutes demo on outage | Current `/chat` home, ChatWorkspace: personal pack request actually fails, neutral new-conversation view remains, no demo fetch/evidence |
| Profile never substitutes demo on outage | Current `/twin`, TwinProfile: personal profile request fails, failure visible, fabricated default code-evidence advantage forbidden |
| ProfileDetail never substitutes demo on outage | Current `/competency`, Competency: personal benchmark fails, error visible, no demo substitution |
| ExamCenter never substitutes demo on outage | Current `/exam`, ExamWorkspace: personal exam request fails, error visible, no invented graded questions |
| DiagnosisReport never substitutes demo on outage | Current ExamReviewPane `/exam/93/report`: actual report request fails, error visible, no invented graded question |
| Learning never substitutes demo on outage | Current `/chat/42`: actual saved study-session request fails, error visible, no demo substitution |
| LearningTask never substitutes demo on outage | Current Materials `/library/materials`: actual personal learning-material request fails, error visible, no demo substitution. This preserves the unavailable-evidence boundary; it does not claim that the retired LearningTask page still exists |
| Five current scoring states, valid zero alongside pending, success without numeric result, historical evidence limitation, positive partial evidence and score precision (9) | `scoring-state-presentation.test.mjs` mounts **current ExamReviewPane**, original synthetic frozen rubric/answers/stale feedback. Presentation-only changes: renderer/DOM wrappers, pending wording, `%` instead of `分`. Retains original evidence/precision assertions |
| Failed reference recording/read cannot reveal reference | Current Questions: actual reference toggle requests server detail; 503 response includes a secret reference sentinel; error visible, sentinel never rendered |
| Practice entry does not prefetch reference; numeric identity stays server-owned | Current Questions `从题库抽题` link really navigates to current ExamWorkspace; no question-detail request. The old per-question numeric-ID button no longer exists. Companion PostgreSQL test `test_numeric_bank_practice_preserves_identity_without_reference_exposure` exercises numeric question creation, exact short code, forbids bank_detail invocation, checks no exposure event. These are separate frontend/server observations; not a claim that the old button still exists |
| Successful reference explains independence impact | Current Questions renders returned reference plus explicit notice; bank_detail records exposure and commits **before** return, independence_snapshot excludes the question family from unassisted independent verification |
| Mapping reads no answer and requires explicit approval; revocation names exact historical rubric version (2) | `retest-mapping-review.test.mjs` mounts current RetestMappingReview, exercises GET/PUT/DELETE, confirms no answer path, exact version on DELETE. Required unconditionally |

The seven outage mappings and three reference/practice mappings are in `current-entry-evidence-safety.test.mjs`. They use actual component render/interaction and synthetic transport. They do not establish real browser layout, actual providers, microphone devices or deployment readiness.

## Evidence and limitations

Coordinating checkout: `.agent-runs/codex-convergence-20261212/verify-tool/`. Always read latest `verify.json` and its exact `attempt`/`inputs.json`; do not treat prior receipts as current. All inputs are fingerprinted before and after execution. Python fixture-only checks override both supported test URL environment variables to a non-listening loopback sentinel, preventing inherited database settings from reaching personal data. Node uses its own lock-matched npm install.

`bank-exposure-pg.log`: 3 passed using the isolated runner and temporary PostgreSQL at `127.0.0.1:19213`, database `interviewbuddy_suite_20261213_010928_e57c55_test`. Includes existing exposure-before-return and same-family independent-exclusion regressions plus the new numeric-practice regression. No credentials, personal records, blind cases or paid models used. The isolated runner keeps its disposable test database for inspection. The shared PG process is owned by the coordinator and remains running.

Baseline `e23c338` has real current-product failures: pending report hides original answer/frozen rubric and completed zero feedback; historical report omits evidence limitation; partial feedback omits saved positive strengths. TwinProfile also displays a default code-evidence advantage during personal-data outage; the coordinator has a separate fix. Those tests must stay failed on the unfixed baseline. The successful-reference notice is a separately authorized, minimal copy fix; it describes verified backend behavior and explicitly distinguishes material delivery from proof of reading.

The verifier is a scoped regression run. PostgreSQL support evidence above is a separate run; Docker-dependent checks remain unverified. No Docker startup, personal-process operation, push or CI change was performed.
