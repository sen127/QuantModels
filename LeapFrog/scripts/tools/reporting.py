import pandas as pd
from pathlib import Path

# Run from anywhere: resolve paths relative to repo root (QuantModels)
REPO_ROOT = Path(__file__).resolve()
# .../QuantModels/LeapFrog/scripts/tools/reporting.py -> QuantModels
REPO_ROOT = REPO_ROOT.parents[3]


def count_parquet(rel_path: str) -> int | None:
    """Return row count for a parquet file, or None if missing/unreadable."""
    p = (REPO_ROOT / rel_path).resolve()
    if not p.exists():
        return None
    try:
        df = pd.read_parquet(p)
        return 0 if df is None else int(len(df))
    except Exception:
        return None


def count_glob(rel_glob: str) -> int:
    """Return number of files matching a glob under repo root."""
    return len(list((REPO_ROOT / rel_glob).parent.glob(Path(rel_glob).name)))


report = []

report.append({
    "step": "00_factset_ingest",
    "input": "market_data/raw/news/manual/*.xlsx",
    "input_count": count_glob("market_data/raw/news/manual/*.xlsx"),
    "output": "LeapFrog/data/outputs/step00_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step00_latest.parquet"),
})

report.append({
    "step": "00b_outlook_local_ingest",
    "input": "market_data/raw/news/emails/factset_alerts_master.parquet",
    "input_count": count_parquet("market_data/raw/news/emails/factset_alerts_master.parquet"),
    "output": "LeapFrog/data/outputs/step00b_outlook.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step00b_outlook.parquet"),
})

report.append({
    "step": "01_event_normalize",
    "input": "LeapFrog/data/outputs/step00_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step00_latest.parquet"),
    "output": "LeapFrog/data/outputs/step01_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step01_latest.parquet"),
})

report.append({
    "step": "02_event_enrich",
    "input": "LeapFrog/data/outputs/step01_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step01_latest.parquet"),
    "output": "(bypassed)",
    "output_count": None,
})

report.append({
    "step": "03_event_classify",
    "input": "LeapFrog/data/outputs/step01_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step01_latest.parquet"),
    "output": "LeapFrog/data/outputs/step03_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step03_latest.parquet"),
})

report.append({
    "step": "04_signal_generation",
    "input": "LeapFrog/data/outputs/step03_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step03_latest.parquet"),
    "output": "LeapFrog/data/outputs/step04_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step04_latest.parquet"),
})

report.append({
    "step": "04_signal_generation_rejects",
    "input": "LeapFrog/data/outputs/step03_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step03_latest.parquet"),
    "output": "LeapFrog/data/outputs/step04_rejects_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step04_rejects_latest.parquet"),
})

report.append({
    "step": "05_allocator",
    "input": "LeapFrog/data/outputs/step04_latest.parquet",
    "input_count": count_parquet("LeapFrog/data/outputs/step04_latest.parquet"),
    "output": "LeapFrog/data/outputs/step05_latest.parquet",
    "output_count": count_parquet("LeapFrog/data/outputs/step05_latest.parquet"),
})


df = pd.DataFrame(report)
print(df.to_string(index=False))
