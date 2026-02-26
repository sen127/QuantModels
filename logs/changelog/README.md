# Changelog Process

This folder is the repository source of truth for engineering history.
It records what changed, why it changed, and how it was validated.

## Purpose

- Canonical audit/history record for code, docs, data layout, and pipeline behavior changes.
- Input source for generated handover notes.
- Durable record that should remain useful even after short-term handover files are removed.

## Not This

- Not a working task board.
- Not a chat transcript.
- Not a handover document.

## Structure

- Daily files: `docs/changelog/<YYYY>/<YYYY-MM-DD>.md`
- One file per day, multiple timestamped entries inside.
- Example: `docs/changelog/2026/2026-02-08.md`

## Entry Format (required)

Each entry should include:

- `Time` (local time, 24h)
- `Area` (model/pipeline/module)
- `Change`
- `Why`
- `Files`
- `Validation`
- `Follow-up` (optional)

Use `docs/changelog/TEMPLATE.md`.

## Non-Redundancy Rules

- Always update changelog first for meaningful work.
- Do not duplicate handover-only sections here (for example, “next-chat prompt” blocks).
- Keep entries factual and concise; avoid speculative plans unless marked as `Follow-up`.
- If handover content is wrong, fix changelog first, then regenerate handover.

## Workflow With Handover

1. Make code/doc/data changes.
2. Add changelog entry in today’s file.
3. Generate handover from changelog and repo state using:
   `/Users/bhimmishra/code_with_bhim/QuantModels/utilities/generate_next_chat_handover.sh`

## Quick Commands

Latest changelog file:

```bash
ls -1 docs/changelog/*/*.md | sort | tail -n 1
```

Print latest changelog path:

```bash
LATEST="$(ls -1 docs/changelog/*/*.md | sort | tail -n 1)" && echo "$LATEST"
```
