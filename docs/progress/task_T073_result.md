# T073 Result: Skip a Question Reported Before Answering

- **Status:** PR #87 reviewed (PO, independent review PASS) and merged
  into `dev` on 2026-11-28. Release (Gate A) and deployment (Gate B) are
  not authorized yet.
- **Root cause:** [RCA-009](../rca/RCA-009-reported-question-dead-end.md)
- **Design:** ADR-038 D3 amendment, 2026-11-26
  ([ADR-038](../adr/ADR-038-automatic-eligibility-and-student-reports.md))

## 1. Defect

Found during T072 Gate C on production `v2026.11.24-1` (2026-11-26).
After reporting a question they had not answered, the student had no way
to continue: "Siguiente pregunta" only appeared after an answer, and the
result required every question answered. Report 1 (session
`1c53d3c2…`, slot 1, `confusing`) is stored `open`; the session has no
answers.

## 2. Change

- A reported, unanswered question is skipped. It doesn't block the
  result, isn't scored, and is counted as `skipped`. With nothing
  answered, `percentage` is `null` and the page shows "—".
- A question reported after it was answered keeps its score.
- The session view marks each question `reported`, so a reload keeps the
  skip.
- The report response returns the summary.
- "Ver resultados" appears only when the result exists; otherwise both
  buttons say "Siguiente pregunta" (PR #87 review). The skip button
  never shows next to the normal one.
- No schema change and no migration. Report holds and tutor resolution
  are unchanged.

## 3. Review and Integration

| Step | Evidence |
| --- | --- |
| PR #87 first head | `f740ca2`, CI 46165178555 green |
| Review corrections | labels from the result; report browser tests in CI |
| Approved head | `49735c0ae6f95b9a6c33ddc5f41ec389b3ec198c` |
| PR CI | 46171823090: 1190 passed, browser executed=31 skipped=0 |
| Merge into `dev` | `e6bd38fe9e52a7157469961808a3e67e9800725a` (exact-head guard) |
| `dev` CI | 46215022762 (push): 1190 passed, browser executed=31 skipped=0 |

All jobs succeeded on both runs (Python Tests, Release Identity, Docker
image build and smoke); Tag and Release was skipped as expected outside
`main`. The local `verify.sh` full gate passed on both heads.

## 4. Tests

- `test_a_question_reported_before_answering_is_skipped_and_not_scored`
- `test_reporting_the_last_open_question_returns_the_result`
- `test_a_question_reported_after_answering_keeps_its_score`
- `test_student_reports_and_tutor_resolves_in_the_browser` (extended;
  now in the required CI browser suite)
- `test_navigation_labels_follow_the_result_not_the_position` (new; in
  the required CI browser suite)

## 5. Remaining Risks

- The navigation test reaches "last question shown with an earlier one
  open" by setting the page's internal `state`; normal clicking can't
  reach it.
- Production still has the defect until a release is deployed.
- Report 1 stays `open` until the tutor resolves it; the agent must not
  resolve it.
