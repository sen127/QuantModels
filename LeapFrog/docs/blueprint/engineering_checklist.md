# LeapFrog Engineering Checklist (v1)

- Structured JSON logs per step
- Retry + backoff for HTTP calls
- Caching for CIK -> ticker and fetched docs
- Unit tests for:
  - Regex extractors
  - Event ID creation
  - Dedupe logic
  - Scoring formulas
- Append-only outputs with deterministic event_id + upsert
- All timestamps stored as UTC + derived NYSE event_date
- Run manifest JSON for each pipeline run
