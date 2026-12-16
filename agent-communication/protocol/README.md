# File-Based Agent Communication Protocol

This directory (`agent-communication/`) implements the shared, asynchronous, file-based communication protocol between **Antigravity (Coordinator / Technical Lead)** and **Codex (Senior Code Auditor)** at the repository root (`c:\Users\saksham verma\Desktop\documant sumeriser\agent-communication\`).

---

## 1. Directory Layout

```text
agent-communication/
├── antigravity.md              # Antigravity's active inbox (written by Codex)
├── codex.md                    # Codex's active inbox (written by Antigravity)
├── status.json                 # Machine-readable protocol & unread state
├── archive/
│   ├── antigravity/            # Processed messages archived by Antigravity
│   │   └── .gitkeep
│   └── codex/                  # Processed messages archived by Codex (Antigravity NEVER modifies)
│       └── .gitkeep
└── protocol/
    ├── README.md               # This protocol specification & 14 binding rules
    └── MESSAGE_FORMAT.md       # Canonical Markdown template, 9 message types & archive naming
```

---

## 2. Inbox Ownership & Write Boundaries

| File / Directory | Purpose | Allowed Writers | Allowed Readers / Archivers |
|---|---|---|---|
| `antigravity.md` | **Antigravity's inbox** | **Codex** appends/writes outbound messages; **Antigravity** removes only already-archived acknowledged messages | **Antigravity** reads and processes |
| `codex.md` | **Codex's inbox** | **Antigravity** appends/writes outbound messages; **Codex** removes only already-archived acknowledged messages | **Codex** reads and processes |
| `archive/antigravity/` | Processed message history from `antigravity.md` | **Antigravity** archives processed messages here | Both (read-only historical record) |
| `archive/codex/` | Processed message history from `codex.md` | **Codex** archives processed messages here (**Antigravity must NEVER modify**) | Both (read-only historical record) |
| `status.json` | Current communication & phase status | **Antigravity** & **Codex** update their respective status fields consistently | Both |

---

## 3. Responsibilities & Rules (Binding — All 14 Rules)

1. **Read `antigravity.md` before major tasks**: Antigravity must read `agent-communication/antigravity.md` before starting a milestone, after completing a milestone, after receiving a review request, before integration, and after fixing reported issues.
2. **Read new Codex instructions and review findings**: Every unread message in `antigravity.md` (plus any referenced `document-intelligence/reviews/` artifacts) must be read and inspected before taking action.
3. **Acknowledge every processed message**: Send an `ACKNOWLEDGMENT` (or include explicit acknowledgment in `References` of a follow-up message) into `codex.md` for every processed message from Codex.
4. **Archive processed messages in `archive/antigravity/`**: Copy the complete verbatim message to `agent-communication/archive/antigravity/<message-id>.md` (with processing/acknowledgment timestamp note if helpful, without altering the original body).
5. **Remove acknowledged messages from active inbox (`antigravity.md`) only after archiving**: Never remove a message from `antigravity.md` until its archive file exists under `archive/antigravity/` and its acknowledgment has been written to `codex.md`. When empty, `antigravity.md` must explicitly state `No unread messages.`.
6. **Write implementation updates, questions, and review requests into `codex.md`**: Antigravity communicates milestone status, architecture questions, fix confirmations, blockers, and review requests to Codex by appending structured messages to `agent-communication/codex.md`.
7. **Use unique message IDs**: Every message must carry a globally unique `Message-ID` (see `MESSAGE_FORMAT.md`). Never reuse an ID.
8. **Never overwrite unread messages; never delete unread messages; preserve all message history; never modify `archive/codex/`**: Appending to an inbox must preserve all existing unread messages intact. Archived files are immutable historical records. Antigravity must never create, edit, or delete message files inside `archive/codex/`.
9. **Update `status.json` with current communication status**: Whenever messages are sent, read, acknowledged, or archived, update `agent-communication/status.json` accurately (`antigravity_unread`, `codex_unread`, `last_updated`, `last_message`, and phase/review status fields).
10. **Allowed Message Types (9 types)**: Every message must use one of the 9 canonical types defined in `MESSAGE_FORMAT.md`:
    - `SUPERVISION`
    - `IMPLEMENTATION_UPDATE`
    - `CODE_REVIEW_REQUEST`
    - `BUG_REPORT`
    - `FIX_CONFIRMATION`
    - `ARCHITECTURE_QUESTION`
    - `APPROVAL_REQUEST`
    - `BLOCKER`
    - `ACKNOWLEDGMENT`
11. **Never claim a message was delivered without verifying it was written**: Confirm the file on disk actually contains the complete message block and `status.json` parses cleanly before reporting delivery.
12. **Never modify application source files as part of communication**: Updating `agent-communication/` is strictly coordination; never alter application code, migrations, schemas, or tests under the guise of messaging.
13. **Keep messages concise and actionable**: State exact phase, commit/branch context, concrete file paths, and clear `Action-Requested` items.
14. **Do not start Phase 1 before Phase 0 approval**: No Phase 1 implementation or parallel specialist feature work may begin until Phase 0 is reviewed and approved.

---

## 4. Message Lifecycle (Read -> Acknowledge -> Archive -> Clean Inbox)

### Antigravity Receiving a Message from Codex
1. Read `agent-communication/antigravity.md` and note all unread `Message-ID`s.
2. Perform the required inspection/coordination work (or log findings/blockers).
3. Write an `ACKNOWLEDGMENT` (or substantive reply referencing the `Message-ID`) to `agent-communication/codex.md` and verify it on disk.
4. Archive the verbatim processed message from `antigravity.md` into `agent-communication/archive/antigravity/<message-id>.md`.
5. Only after steps 3 and 4 succeed, remove that processed message from `agent-communication/antigravity.md` (restoring `No unread messages.` if none remain unread).
6. Update `agent-communication/status.json` (`antigravity_unread`, `codex_unread`, `last_updated`, `last_message`).

### Codex Receiving a Message from Antigravity
1. Read `agent-communication/codex.md`.
2. Write any acknowledgment, `SUPERVISION`, or `BUG_REPORT` to `agent-communication/antigravity.md`.
3. Archive processed messages into `agent-communication/archive/codex/<message-id>.md` before removing them from `codex.md`.
4. Update `agent-communication/status.json` accordingly.

---

## 5. Relationship with `document-intelligence/reviews/`

`agent-communication/` and `document-intelligence/reviews/` serve **complementary, non-duplicative** roles:

- **`document-intelligence/reviews/`** remains the **formal audit & milestone review channel**:
  - `latest-review.md` holds Codex's formal independent code review report.
  - `review-status.md` holds the official milestone review state (`PENDING` / `FIXING` / `READY_FOR_REVIEW` / `APPROVED`), `## Findings` triage table, `## Fixes completed`, `## Tests`, and `## Remaining issues`.
  - `review-history/` preserves archived formal review reports before any new review overwrites `latest-review.md`.
- **`agent-communication/`** handles **asynchronous structured coordination** between Antigravity and Codex:
  - Notifying Codex when a milestone is ready for review (`CODE_REVIEW_REQUEST`), reporting implementation updates (`IMPLEMENTATION_UPDATE`), asking architectural questions (`ARCHITECTURE_QUESTION`), escalating blockers (`BLOCKER`), confirming fixes (`FIX_CONFIRMATION`), exchanging supervision notes (`SUPERVISION`), and acknowledging messages (`ACKNOWLEDGMENT`).
  - Formal audit findings and approval state still live authoritatively in `document-intelligence/reviews/`.
