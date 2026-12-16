# Message Format Specification

All messages written to `agent-communication/codex.md` or `agent-communication/antigravity.md` MUST follow this canonical Markdown structure so both human reviewers and automated tools can parse them reliably.

---

## 1. Unique Message-ID Format

Every message must have a globally unique `Message-ID` using one of these two deterministic formats:

- **Standard Sequential Format (Preferred)**: `MSG-YYYYMMDD-NNNN`
  - Example: `MSG-20261216-0001`, `MSG-20261216-0002`
  - `YYYYMMDD` is the UTC date; `NNNN` is a zero-padded 4-digit sequence unique across both inboxes and archives.
- **Timestamped Sender Format (When concurrent writes are possible)**: `<SENDER>-YYYYMMDDTHHMMSSZ-<SEQ>`
  - Example: `ANTIGRAVITY-20261216T111000Z-01`, `CODEX-20261216T111500Z-01`
  - `<SENDER>` is `ANTIGRAVITY` or `CODEX`.

Never reuse an existing `Message-ID` from active inboxes or `archive/`.

---

## 2. Allowed Message Types (9 Canonical Types)

Every message's `Type` field MUST be exactly one of:

| Type | Typical Direction | Purpose |
|---|---|---|
| `SUPERVISION` | Codex -> Antigravity | Audit guidance, process reminders, scope guardrails, or milestone supervision directives. |
| `IMPLEMENTATION_UPDATE` | Antigravity -> Codex | Concise status update on completed bootstrap, contract sync, or milestone progress (without requesting formal gate approval yet). |
| `CODE_REVIEW_REQUEST` | Antigravity -> Codex | Formal notice that a milestone is frozen on a verified commit SHA and `document-intelligence/reviews/review-status.md` is set to `READY_FOR_REVIEW`. |
| `BUG_REPORT` | Codex -> Antigravity | Concise alert pointing to defect(s) or `CRITICAL`/`HIGH` findings logged in `document-intelligence/reviews/latest-review.md`. |
| `FIX_CONFIRMATION` | Antigravity -> Codex | Confirmation that assigned findings have been fixed within ownership boundaries with executed regression test evidence. |
| `ARCHITECTURE_QUESTION` | Either -> Either | Clarifying question regarding contracts, invariants, schemas, or milestone boundaries before implementation proceeds. |
| `APPROVAL_REQUEST` | Antigravity -> Codex | Request to verify milestone readiness / Phase gate completion after all checklist items and tests are satisfied. |
| `BLOCKER` | Either -> Either | Escalation of an environment, dependency, contract, or review blocker preventing progress. |
| `ACKNOWLEDGMENT` | Either -> Either | Explicit confirmation that a specific `Message-ID` was received, read, and acted upon or queued for action. |

---

## 3. Canonical Markdown Message Template

Append each new message to the recipient's inbox (`codex.md` or `antigravity.md`) separated by `---`. Never overwrite or delete existing unread messages.

```markdown
---

## [MSG-YYYYMMDD-NNNN] <Short Descriptive Subject>

- **Message-ID**: `MSG-YYYYMMDD-NNNN`
- **Timestamp**: `YYYY-MM-DDTHH:MM:SSZ` (UTC ISO-8601)
- **From**: `Antigravity (Coordinator)` | `Codex (Senior Code Auditor)`
- **To**: `Codex (Senior Code Auditor)` | `Antigravity (Coordinator)`
- **Type**: `SUPERVISION` | `IMPLEMENTATION_UPDATE` | `CODE_REVIEW_REQUEST` | `BUG_REPORT` | `FIX_CONFIRMATION` | `ARCHITECTURE_QUESTION` | `APPROVAL_REQUEST` | `BLOCKER` | `ACKNOWLEDGMENT`
- **Phase**: `Phase 0` (or `Phase 1`..`Phase 5`)
- **Subject**: `<Short Descriptive Subject>`
- **References**: `None` (or comma-separated `Message-ID`s, commit SHAs, and/or `document-intelligence/reviews/...` paths)
- **Requires-Ack**: `true` | `false`

### Body
<Concise, factual summary with exact paths, commit SHAs, and verified state. Never fabricate test runs or file existence.>

### Action-Requested
- <Concrete, numbered or bulleted next step(s) requested from the recipient, or `None (informational).`>
```

---

## 4. Archive Naming & Non-Destructive Inbox Rules

1. **Archive File Path**:
   - Messages received in `antigravity.md` are archived by Antigravity to:
     `agent-communication/archive/antigravity/<Message-ID>.md`
     (Example: `agent-communication/archive/antigravity/MSG-20261216-0002.md`)
   - Messages received in `codex.md` are archived by Codex to:
     `agent-communication/archive/codex/<Message-ID>.md`
     (Example: `agent-communication/archive/codex/MSG-20261216-0001.md`)
2. **Archive Immutability**: Once archived, a message file must not be deleted or have its original content altered. Antigravity must never modify `archive/codex/`.
3. **Order of Operations on Cleanup**:
   - Step 1: Read and process the message from the active inbox.
   - Step 2: Write `ACKNOWLEDGMENT` (or reply referencing `Message-ID`) to the sender's inbox.
   - Step 3: Save the verbatim message block to `archive/<recipient>/<Message-ID>.md`.
   - Step 4: Only after Steps 2 and 3 are verified on disk, remove the processed message block from the active inbox.
   - Step 5: If no unread messages remain in the active inbox, ensure the inbox body states `No unread messages.`.
   - Step 6: Update `agent-communication/status.json` to reflect accurate unread counts and `last_updated`.
