# Handover Logs README

This folder stores generated handover notes used to continue work in the next chat/session.

## Naming Convention

- Standard file name:
  - `next_chat_handover_YYYYMMDD_HHMM.md`
- Example:
  - `next_chat_handover_20260208_0422.md`

Use this convention for all new handover files.

## Purpose

- Short-term baton pass for the next chat.
- Summarizes current state, pending items, and immediate next actions.
- Generated from changelog + repository context.

## Not This

- Not the canonical change history.
- Not a replacement for daily changelog entries.

## Standard Handover Structure

Each handover note should include these sections in order:

1. `Repository`
2. `Core Docs To Follow`
3. `Chat Context (How This Started)`
4. `What Was Implemented`
5. `What Was Not Implemented / Deferred`
6. `Pending Items / Risks`
7. `Latest Changelog Entries (Verbatim Block)`
8. `Key Files Touched (Parsed)`
9. `Next Actions (Suggested)`
10. `Paste-Into-Next-Chat Prompt`

## Generation

- Primary generator script:

`/Users/bhimmishra/code_with_bhim/QuantModels/utilities/generate_next_chat_handover.sh`

Run:

```bash
/Users/bhimmishra/code_with_bhim/QuantModels/utilities/generate_next_chat_handover.sh
```

## Non-Redundancy Rules

- Treat handover as a derived artifact; changelog is the source of truth.
- Update changelog first, then generate handover.
- Avoid manual hand edits unless urgently needed; prefer regenerating.
- If both changelog and handover disagree, changelog wins and handover must be regenerated.

## Retention Rules

- Keep only the most recent handover file for normal use.
- Optionally keep one previous file temporarily during active transition.
- Remove duplicate same-content files (for example two timestamps with identical body).
