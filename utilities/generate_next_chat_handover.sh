#!/usr/bin/env bash
set -euo pipefail

# Purpose:
# Generate a standardized, copy-paste-ready handover context for the next chat.
# Standard sections:
# - Chat context and how it started
# - What was implemented
# - What was not implemented / deferred
# - Pending items and next actions

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

MAX_ENTRIES="${MAX_ENTRIES:-6}"
STAMP="$(date '+%Y%m%d_%H%M')"
OUT_DIR="${REPO_ROOT}/logs/handover"
OUT_FILE="${OUT_DIR}/next_chat_handover_${STAMP}.md"
mkdir -p "${OUT_DIR}"

LATEST_CHANGELOG="$(
  find docs/changelog -maxdepth 2 -type f -name '*.md' \
    | grep -E 'docs/changelog/[0-9]{4}/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md$' \
    | sort \
    | tail -n 1 \
    || true
)"
if [[ -z "${LATEST_CHANGELOG}" ]]; then
  echo "[handover] ERROR: No date-stamped changelog file found under docs/changelog."
  exit 1
fi
ARCH_DOC="${REPO_ROOT}/docs/universal_architecture_spec.md"
DATA_SPEC="${REPO_ROOT}/docs/universal_data_spec.md"

ENTRY_BLOCK="$(
  awk -v max="${MAX_ENTRIES}" '
    /^## / {
      sec++
      if (sec > 0 && !(sec in block)) block[sec] = ""
      block[sec] = block[sec] $0 ORS
      next
    }
    sec >= 1 {
      block[sec] = block[sec] $0 ORS
    }
    END {
      start = sec - max + 1
      if (start < 1) start = 1
      for (i = start; i <= sec; i++) {
        printf "%s", block[i]
      }
    }
  ' "${LATEST_CHANGELOG}"
)"

IMPLEMENTED_SUMMARY="$(
  printf "%s\n" "${ENTRY_BLOCK}" \
  | awk '
      /^## / {
        section=$0
        sub(/^##[[:space:]]*/, "", section)
        next
      }
      /^[[:space:]]*-[[:space:]]*Change:[[:space:]]*`/ {
        line=$0
        sub(/^[[:space:]]*-[[:space:]]*Change:[[:space:]]*`/, "", line)
        sub(/`[[:space:]]*$/, "", line)
        if (section != "") {
          print "- " section ": " line
        }
      }
    '
)"
if [[ -z "${IMPLEMENTED_SUMMARY}" ]]; then
  IMPLEMENTED_SUMMARY="- No explicit implemented items parsed from latest changelog entries."
fi

KEY_FILES="$(
  printf "%s\n" "${ENTRY_BLOCK}" \
  | sed -n 's/^[[:space:]]*-[[:space:]]*`\([^`]*\)`/\1/p' \
  | grep -E '^(/|[A-Za-z0-9_.-]+/)' \
  | awk '!seen[$0]++' \
  | sed 's#^#- #' \
  || true
)"

if [[ -z "${KEY_FILES}" ]]; then
  KEY_FILES="- (No parsed file list from latest changelog entries)"
fi

OPEN_ITEMS=""
if grep -q "def normalize_av_quotes" HoneyDew/scripts/step97_hd_download_options.py \
  && grep -q "def normalize_av_quotes" WhiteLotus/scripts/wl_00_download_options.py; then
  OPEN_ITEMS+="- AV normalize function is duplicated in Step97 and WhiteLotus; consider centralizing in utilities.\n"
fi

if [[ -d market_data/raw/ohlcv_daily/tiingo/by_ticker ]]; then
  OHL_RAW_COUNT="$(find market_data/raw/ohlcv_daily/tiingo/by_ticker -maxdepth 1 -type f -name '*.parquet' | wc -l | tr -d ' ')"
  if [[ "${OHL_RAW_COUNT}" -eq 0 ]]; then
    OPEN_ITEMS+="- Central market_data/raw/ohlcv_daily/tiingo/by_ticker appears empty; verify migration.\n"
  fi
fi

if [[ ! -f market_data/processed/tickers/ticker_universe.txt ]]; then
  OPEN_ITEMS+="- Ticker universe not found at market_data/processed/tickers/ticker_universe.txt.\n"
fi

if [[ -z "${OPEN_ITEMS}" ]]; then
  OPEN_ITEMS="- No automatically detected architecture follow-up items.\n"
fi

NOT_IMPLEMENTED="$(
  printf "%s\n" "${ENTRY_BLOCK}" \
  | sed -n 's/^[[:space:]]*-[[:space:]]*Follow-up:[[:space:]]*`\([^`]*\)`/- \1/p'
)"
if [[ -z "${NOT_IMPLEMENTED}" ]]; then
  NOT_IMPLEMENTED="- No explicit deferred/not-implemented items captured in latest changelog entries."
fi

{
  echo "# Next Chat Handover"
  echo
  echo "Use this context in the next chat as-is."
  echo
  echo "## Repository"
  echo "- Root: ${REPO_ROOT}"
  echo "- Branch: $(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")"
  echo "- HEAD: $(git rev-parse --short HEAD 2>/dev/null || echo "unknown")"
  echo
  echo "## Core Docs To Follow"
  echo "- ${DATA_SPEC}"
  echo "- ${ARCH_DOC}"
  echo "- ${LATEST_CHANGELOG}"
  echo
  echo "## Chat Context (How This Started)"
  echo "- This handover is generated from the latest changelog context in \`${LATEST_CHANGELOG}\`."
  echo "- Session objective: continue the latest implementation thread without losing repository state."
  echo "- Context source: most recent ${MAX_ENTRIES} changelog entries plus core architecture/data specs."
  echo
  echo "## What Was Implemented"
  echo "${IMPLEMENTED_SUMMARY}"
  echo
  echo "## What Was Not Implemented / Deferred"
  echo "${NOT_IMPLEMENTED}"
  echo
  echo "## Pending Items / Risks"
  printf "%b" "${OPEN_ITEMS}"
  echo
  echo "## Latest Changelog Entries (Verbatim Block)"
  echo
  echo "${ENTRY_BLOCK}"
  echo
  echo "## Key Files Touched (Parsed)"
  echo "${KEY_FILES}"
  echo
  echo "## Next Actions (Suggested)"
  echo "1. Confirm Step97 -> Step98 -> Step99 run on current date with AV snapshots."
  echo "2. If needed, centralize duplicated AV normalization logic into utilities."
  echo "3. Keep changelog updated for each code change in this session."
  echo
  echo "## Paste-Into-Next-Chat Prompt"
  echo '```'
  echo "Continue from current state in ${REPO_ROOT}. Use ${ARCH_DOC} and ${LATEST_CHANGELOG} as the working contract. Do not revert unrelated changes. First validate Step97->Step98->Step99 AV flow and then implement any remaining architecture cleanup."
  echo '```'
} > "${OUT_FILE}"

echo "[handover] Created: ${OUT_FILE}"
echo "[handover] Changelog source: ${LATEST_CHANGELOG}"
echo "[handover] Entries included: ${MAX_ENTRIES}"
