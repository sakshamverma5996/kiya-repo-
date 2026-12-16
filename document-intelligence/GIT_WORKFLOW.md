# GIT_WORKFLOW.md — Branching Strategy, Worktree Support & Codex Code Review Workflow

---

## 1. Repository Layout & Branch Architecture

- **Git Repository Root**: `c:\Users\saksham verma\Desktop\documant sumeriser` (containing `AGENTS.md`, `.gitignore`, and `document-intelligence/`). Keeping `.git` at the shared working directory root ensures Codex can inspect `AGENTS.md`, `document-intelligence/`, and full Git history directly from the shared workspace.
- **Primary Branches**:
  - `main`: Protected release/milestone-approved branch. Merged from `develop` **only** after Codex milestone `APPROVED` and human owner sign-off.
  - `develop`: Active integration branch where Coordinator merges verified specialist feature branches.
- **Specialist Feature Branches**:
  - `feature/backend` — Agent 1 (Backend Developer)
  - `feature/document-processing` — Agent 2 (Document Processing Developer)
  - `feature/intelligence` — Agent 3 (Intelligence Developer)
  - `feature/frontend` — Agent 4 (Frontend Developer)
  - `feature/qa-evaluation` — Agent 5 (QA and Integration Developer)

---

## 2. Environment Verification: Agents, Worktrees & Feature Branches

Phase 0 empirically verifies environment capabilities before Phase 1 begins:

1. **Independent Teamwork Agents**: Empirically verified via `invoke_subagent` (`teamwork` coordinator and its read-only spec reviewer subagent executed during Phase 0). Additional runtime specialist types (`self`, `research`, or dynamically defined specialist subagents via `define_subagent`) are available to the Coordinator in Phases 1–5 with explicit file-ownership prompts; the host does **not** enforce OS-level per-agent filesystem ACLs automatically, so ownership boundaries are enforced via prompt scope + Coordinator pre-merge diff checks.
2. **Independent Worktrees**:
   - **Git-level (Empirically Verified)**: `git version 2.53.0.windows.1` and `git worktree list` run cleanly on this Windows host.
   - **Teamwork subagent-level (`Workspace: "branch"` / `"share"`)**: **Unverified / not empirically tested** in Phase 0, and subagents default to `Workspace: "inherit"` (shared working tree).
   - **Practical Safeguard**: Because agents running with `Workspace: "inherit"` share the same filesystem working directory, parallel agents MUST NEVER run `git checkout` concurrently in the shared root directory! Instead:
     - **Option A (Recommended for Parallel Execution)**: Use explicit `git worktree` directories (`git worktree add ../wt-<role> <branch>`) so each specialist works in an isolated checkout without checkout races, OR
     - **Option B (Single-Tree Fallback)**: If worktrees are not mounted into subagents, keep `develop` checked out in the main working tree and enforce the **strict non-overlapping file ownership matrix** while Coordinator commits/merges cleanly into each branch.
3. **Feature Branches (Empirically Verified)**: Local Git branches (`main`, `develop`, and all five `feature/*` branches) were created and verified via `git branch -v`.

---

## 3. Commit & Merge Rules

- **Conventional Commit Format**: `<type>(<scope>): <summary>` (e.g., `feat(backend): add 14-entity SQLAlchemy models`, `fix(retrieval): handle empty workspace FTS query`).
- **Pre-Commit Checks**: Specialists must never commit `.env`, API keys, `storage/` runtime uploads, or changes outside their owned directories.
- **Coordinator-Only Merges**: Only the Coordinator merges `feature/* -> develop` and `develop -> main`.
- **Rebase / Sync**: After `develop` advances, specialists rebase or merge `develop` into their branch (via their own worktree or Coordinator coordination) before continuing.

---

## 4. Shared Code Review Workflow (Codex as Independent Senior Code Auditor)

`document-intelligence/reviews/` is the **sole** formal code audit and review-status channel with Codex. Asynchronous structured coordination messages, acknowledgments, and archives between Antigravity and Codex use `../agent-communication/` (see Section 5 below).

### Mandatory Pre-Milestone Rule
Before starting any new milestone, every agent and the Coordinator must inspect:
1. `document-intelligence/reviews/review-status.md`
2. `document-intelligence/reviews/latest-review.md`

### 12-Step Milestone Review & Regression Cycle
1. **Complete & Integrate Milestone**: Coordinator merges milestone feature branches to `develop`, confirms clean build/smoke check, and verifies no unowned files were altered.
2. **Transition to `READY_FOR_REVIEW`**: Coordinator updates `reviews/review-status.md` with:
   - Current milestone
   - Current Git branch (`develop` or milestone branch)
   - Exact Git commit SHA (`git rev-parse HEAD`)
   - Executed test summary
   - `Review status: READY_FOR_REVIEW`
3. **Archive Previous Review (Before Overwrite)**: Before any new Codex report overwrites `reviews/latest-review.md`, copy the existing `latest-review.md` (whenever its status is not initial `PENDING`) to `reviews/review-history/<YYYYMMDD-HHMMSS>-<milestone>.md`. Never modify or delete archived files.
4. **Codex Independent Audit**: Codex inspects the actual repository, Git commit, and test evidence, and writes findings to `reviews/latest-review.md`. **Codex must NEVER modify application code, migrations, schemas, or tests.**
5. **Log & Classify Findings**: Coordinator reads `reviews/latest-review.md` and populates `## Findings` in `reviews/review-status.md` with `Finding ID | Severity | Description | Assigned Agent | Status`. Severities:
   - `CRITICAL`: Data loss, security/secret leak, fabricated citations/metrics, broken core invariant, crash in primary path.
   - `HIGH`: Contract violation, missing verification/conflict preservation, major performance/correctness bug.
   - `MEDIUM`: Edge-case defect, incomplete error handling, moderate tech debt.
   - `LOW`: Minor style/maintainability improvement.
   - `INFORMATIONAL`: Observation or future enhancement note.
6. **Code Examination Before Disposition**: Never dismiss a finding without inspecting the actual code. If a finding is inaccurate, record concrete file paths, line references, and test evidence in `review-status.md`.
7. **Set `FIXING` & Assign Owners**: Coordinator sets `Review status: FIXING` and routes each finding to the agent owning those files.
8. **Implement Fixes**: Each specialist fixes only findings inside their owned paths.
9. **Write & Execute Regression Tests**: QA & Integration Developer (with owning specialist support) adds regression tests for every `CRITICAL` and `HIGH` finding and **executes them**. Never claim a test passed without running it.
10. **Verify & Record Fixes**: Coordinator inspects code diffs and test execution outputs, then updates `## Fixes completed` and `## Tests` in `reviews/review-status.md`.
11. **Submit for Re-Review**: Coordinator archives the previous `latest-review.md` to `reviews/review-history/`, updates `Reviewed commit` and sets `Review status: READY_FOR_REVIEW`, and triggers Codex re-review.
12. **Milestone Approval (`APPROVED`)**: Coordinator may set `Review status: APPROVED` **only when**:
    - Zero unresolved `CRITICAL` findings remain.
    - Zero unresolved `HIGH` findings remain.
    - All required unit, integration, and regression tests pass on the reviewed commit.
    - Remaining `MEDIUM` / `LOW` findings have documented dispositions in `## Remaining issues`.
    - The human project owner can inspect the outcome (Codex provides independent technical review, **not** final project authorization).

---

## 5. File-Based Agent Communication Protocol (`../agent-communication/`)

Alongside the 12-step `reviews/` audit cycle above, Antigravity (Coordinator) and Codex use `../agent-communication/` for structured asynchronous inbox coordination:

- **Inboxes**:
  - `../agent-communication/antigravity.md` — Antigravity's inbox (written by Codex).
  - `../agent-communication/codex.md` — Codex's inbox (written by Antigravity).
- **Lifecycle & Non-Destructive Rules**:
  1. Antigravity reads `antigravity.md` before major tasks (milestone start/completion, review request, integration, post-fix).
  2. Every processed message is acknowledged in the sender's inbox and archived verbatim (`archive/antigravity/<Message-ID>.md` or `archive/codex/<Message-ID>.md`) before removal from the active inbox.
  3. Unread messages are never overwritten or deleted; `archive/codex/` is never modified by Antigravity; unique `Message-ID`s and canonical message types are enforced (`../agent-communication/protocol/MESSAGE_FORMAT.md`).
  4. `../agent-communication/status.json` is updated on every send, read, acknowledgment, or archive operation.
  5. Communication updates never modify application source files, and Phase 1 does not start before Phase 0 approval (`../agent-communication/protocol/README.md`).
