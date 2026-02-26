"""Dedupe + upsert helpers.
- Append-only tables with deterministic event_id
- Maintain event_state transitions
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


_IMMUTABLE_FIELDS = {"event_id", "created_utc", "source", "source_ref"}


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_rows(obj: Any) -> list[dict]:
    if obj is None:
        return []
    if isinstance(obj, list):
        return [dict(r) for r in obj]
    if isinstance(obj, dict):
        return [dict(obj)]
    # pandas DataFrame support (optional)
    if hasattr(obj, "to_dict"):
        return [dict(r) for r in obj.to_dict(orient="records")]
    raise TypeError("Unsupported input type for upsert_events")


def upsert_events(df_existing, df_new, key_col: str = "event_id"):
    existing_rows = _to_rows(df_existing)
    new_rows = _to_rows(df_new)

    by_key: dict[str, dict] = {}
    for row in existing_rows:
        k = row.get(key_col)
        if k is None:
            continue
        by_key[str(k)] = dict(row)

    now = _now_utc_iso()

    for row in new_rows:
        k = row.get(key_col)
        if k is None:
            continue
        k = str(k)
        if k not in by_key:
            merged = dict(row)
            merged.setdefault("created_utc", now)
            merged["last_updated_utc"] = now
            by_key[k] = merged
        else:
            current = by_key[k]
            # preserve immutable fields if already present
            for field in _IMMUTABLE_FIELDS:
                if field in current:
                    row.pop(field, None)
            current.update(row)
            current.setdefault("created_utc", now if "created_utc" not in current else current["created_utc"])
            current["last_updated_utc"] = now
            by_key[k] = current

    # preserve deterministic order: existing first, then new
    ordered_keys: list[str] = []
    for row in existing_rows:
        k = row.get(key_col)
        if k is not None:
            k = str(k)
            if k in by_key and k not in ordered_keys:
                ordered_keys.append(k)
    for row in new_rows:
        k = row.get(key_col)
        if k is not None:
            k = str(k)
            if k in by_key and k not in ordered_keys:
                ordered_keys.append(k)

    return [by_key[k] for k in ordered_keys]


_STATE_ORDER = ["NEW", "PARSED", "CLASSIFIED", "SIGNALLED"]


def transition_state(state_df, event_id: str, new_status: str, reason_code: str | None = None):
    rows = _to_rows(state_df)
    by_id = {r.get("event_id"): dict(r) for r in rows if r.get("event_id") is not None}

    current = by_id.get(event_id)
    now = _now_utc_iso()

    if current is None:
        if new_status not in {"NEW", "SKIPPED", "PARSED", "CLASSIFIED"}:
            raise ValueError(f"Invalid initial status transition to {new_status}")
        by_id[event_id] = {
            "event_id": event_id,
            "status": new_status,
            "last_updated_utc": now,
            "reason_code": reason_code,
        }
        return list(by_id.values())

    current_status = current.get("status")

    if current_status == "SKIPPED":
        raise ValueError("SKIPPED is terminal")

    if current_status == "PRUNED":
        raise ValueError("PRUNED is terminal")

    if current_status == "SIGNALLED" and new_status != "SIGNALLED":
        raise ValueError("SIGNALLED is terminal")

    if new_status == "PRUNED":
        if current_status != "CLASSIFIED":
            raise ValueError("Only CLASSIFIED can transition to PRUNED")
    elif new_status == "SKIPPED":
        if current_status not in {"NEW", "PARSED"}:
            raise ValueError("Only NEW or PARSED can transition to SKIPPED")
    elif new_status != current_status:
        # enforce linear progression
        try:
            cur_idx = _STATE_ORDER.index(current_status)
            new_idx = _STATE_ORDER.index(new_status)
        except ValueError as exc:
            raise ValueError("Invalid status") from exc
        if new_idx != cur_idx + 1:
            raise ValueError(f"Invalid transition {current_status} -> {new_status}")

    current["status"] = new_status
    current["last_updated_utc"] = now
    if reason_code is not None:
        current["reason_code"] = reason_code
    by_id[event_id] = current
    return list(by_id.values())
