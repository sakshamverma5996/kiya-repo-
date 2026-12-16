# Reviews Directory — Independent Codex Code Audit Channel

This directory is the **sole** communication channel between the Document Intelligence engineering team and **Codex (Senior Code Auditor)**.

## Directory Contents

- `latest-review.md` — Written by Codex with the latest independent milestone audit report. **Never overwrite this file without first archiving the prior report into `review-history/`.**
- `review-status.md` — Maintained by the Coordinator to track current milestone state, finding triage, assigned agents, fix verification, and test execution evidence.
- `review-history/` — Immutable archive of prior `latest-review.md` reports (`YYYYMMDD-HHMMSS-<milestone>.md`). Never overwrite or delete historical review files.

## Rules Summary

1. Check `review-status.md` and `latest-review.md` before starting any new milestone.
2. Codex inspects source code and Git state read-only and never modifies application or test files.
3. Findings are classified as `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, or `INFORMATIONAL`.
4. Never dismiss a finding without examining the actual code and recording evidence in `review-status.md`.
5. Never mark a milestone `APPROVED` while any `CRITICAL` or `HIGH` finding remains open or required regression tests have not been executed.
6. Codex provides independent technical verification, not final project authorization (which remains with the human project owner).
